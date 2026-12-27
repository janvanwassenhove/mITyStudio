"""A score that was read (score_vision.py) -> a song.

Notation is taken over note by note: the printed melody on the printed words,
every other staff on its own instrument, repeats and verses written out.

A chord sheet has no notes. What it does say is kept to the letter (each chord
on its own word, the capo, the tempo); the band and the tune are written here
around those chords.
"""
from __future__ import annotations

import random
import re

from ..models.song import (Clip, LyricsLine, NoteEvent, Section, SectionChord,
                           SongProject, Track)
from . import chords, genres, lyric_text, music_gen
from .score_vision import bar_filled, play_through, voice_part, voices_of

# instrument in the reading -> (track type, General MIDI program)
INSTRUMENTS = {
    "piano": ("keys", 0), "organ": ("keys", 16), "guitar": ("guitar", 25),
    "bass": ("bass", 33), "strings": ("strings", 48), "brass": ("brass", 61),
    "woodwind": ("brass", 73), "synth": ("synth", 80), "drums": ("drums", 0),
}
MAX_BARS = 400


# --- the order in which the bars sound ----------------------------------------

def play_order(bars: list[dict], verses: int = 1) -> list[tuple[int, int]]:
    """[(index of the bar, which time through: 0, 1, ...)], with repeats,
    first and second endings and D.C./D.S. written out."""
    order: list[tuple[int, int]] = []
    start, turn, i = 0, 0, 0
    jumped, to_coda, to_fine = False, False, False
    open_start = max((k for k, b in enumerate(bars) if b.get("repeat_start")),
                     default=None)
    closed = open_start is not None and any(
        b.get("repeat_end") for b in bars[open_start:])
    extra = 0

    def marks(b: dict) -> str:
        m = b.get("mark") or []
        return " ".join(m if isinstance(m, list) else [str(m)]).lower()

    while i < len(bars) and len(order) < MAX_BARS:
        b = bars[i]
        if b.get("repeat_start") and i != start:
            start, turn = i, 0
        ending = [int(e) for e in (b.get("ending") or [])
                  if str(e).isdigit()] if isinstance(b.get("ending"), list) \
            else []
        if ending and (turn + 1) not in ending and not jumped:
            # on to the ending for this time through
            k = i + 1
            while k < len(bars) and not (isinstance(bars[k].get("ending"), list)
                                         and bars[k]["ending"]
                                         and (turn + 1) in bars[k]["ending"]):
                if not bars[k].get("ending") and bars[k - 1].get("repeat_end"):
                    break
                k += 1
            i = k
            continue
        order.append((i, turn))
        if to_coda and "to coda" in marks(b):
            coda = next((k for k in range(len(bars) - 1, i, -1)
                         if "coda" in marks(bars[k]).replace("to coda", "")),
                        None)
            to_coda = False
            if coda is not None:
                i = coda
                continue
        if to_fine and "fine" in marks(b):
            break
        if b.get("repeat_end") and not jumped:
            times = max([2] + [e for x in bars[start:i + 1]
                               if isinstance(x.get("ending"), list)
                               for e in x["ending"] if isinstance(e, int)]
                        ) if not ending else max(ending) + 1
            if turn + 1 < times:
                turn += 1
                i = start
                continue
            start, turn = i + 1, 0
        jump = str(b.get("jump") or "").lower().replace(" ", "")
        if jump and not jumped:
            jumped = True
            to_coda, to_fine = "coda" in jump, "fine" in jump
            i = next((k for k, x in enumerate(bars) if "segno" in marks(x)), 0) \
                if jump.startswith(("d.s", "ds")) else 0
            turn = 0
            continue
        i += 1
        # the paper stops before the repeat closes, but there are more verses
        if i == len(bars) and open_start is not None and not closed \
                and not jumped and extra < verses - 1:
            extra += 1
            start, turn, i = open_start, extra, open_start
    return order


# --- notation -----------------------------------------------------------------

def _names(reading: dict) -> dict[str, tuple[str, list[dict]]]:
    """Which staves make one track: both hands of a piano do."""
    groups: dict[str, tuple[str, list[dict]]] = {}
    for part in reading.get("parts", []):
        kind = part.get("instrument") or "piano"
        if kind == "voice":
            continue
        name = re.sub(r"\b(right|left)\b|\bhand\b|\b[RL]\.?H\.?\b|[()]", "",
                      str(part.get("name") or kind), flags=re.I).strip(" -,")
        name = name or kind.title()
        key = "piano" if kind == "piano" else f"{kind}:{name.lower()}"
        groups.setdefault(key, (name, []))[1].append(part)
    return groups


def _line_text(syllables: list[str]) -> str:
    text = ""
    for s in syllables:
        if s == "_":
            continue
        text += s[:-1] if s.endswith("-") and len(s) > 1 else s + " "
    return text.strip()


def _cut_lines(notes: list[dict], bpm: float) -> list[list[dict]]:
    """Sung notes -> lines: a line ends where the singer can breathe."""
    lines: list[list[dict]] = []
    second = bpm / 60
    for n in notes:
        if lines:
            last = lines[-1]
            rest = n["at"] - (last[-1]["at"] + last[-1]["beats"])
            count = sum(x["word"] != "_" for x in last)
            word_done = not last[-1]["word"].endswith("-")
            mark = last[-1]["word"][-1:] in ".!?;:"
            if n["word"] != "_" and word_done and (
                    rest >= 1.2 * second or (rest >= 0.3 * second and count >= 4)
                    or (mark and count >= 3) or count >= 16
                    or n["pass"] != last[-1]["pass"]):
                lines.append([])
        else:
            lines.append([])
        lines[-1].append(n)
    return lines


def _from_notation(reading: dict, project: SongProject) -> list[str]:
    bars, warnings = reading["bars"], []
    bpb = project.beats_per_bar
    singer = voice_part(reading)
    has_words = singer is not None and any(any(b["words"]) for b in bars)
    verses = max((len(b["words"]) for b in bars), default=1)
    order = play_order(bars, max(verses, 1))

    # where every bar starts; a pickup counts back from the first full bar
    starts, beat = [], 0.0
    first = bars[order[0][0]]
    pickup = 0.0
    if len(order) > 1:
        filled = max((bar_filled(first, p) for p in reading["parts"]),
                     default=0.0)
        if 0 < filled < first["beats"] - 0.05:
            pickup = first["beats"] - filled
    for i, _turn in order:
        starts.append(beat)
        beat += bars[i]["beats"]
    total = beat

    # --- the singing
    sung: list[dict] = []
    if has_words:
        played = play_through(reading, singer, [
            (bars[i], min(turn, len(voices_of(bars[i], singer["id"])) - 1)
             if len(voices_of(bars[i], singer["id"])) > 1 else 0)
            for i, turn in order])
        # The words count the notes as they are printed. After a repeat the
        # singer comes in on a bar that began with a held note: no word there.
        printed = [[{round(n["at"], 2) for n in notes} for notes in
                    play_through(reading, singer, [(b, v) for b in bars])]
                   for v in range(max(verses, 1))]
        up = int(singer.get("transpose") or 0)
        for k, ((i, turn), notes) in enumerate(zip(order, played)):
            words = bars[i]["words"]
            verse = words[turn] if turn < len(words) else []
            if not verse and sum(bool(w) for w in words) == 1 and (
                    turn == 0 or len(words) == 1):
                verse = next(w for w in words if w)     # the same every time
            if not verse:
                continue                 # this verse does not sing here
            struck = printed[min(turn, len(printed) - 1)][i]
            notes = [n for n in notes if round(n["at"], 2) in struck]
            for j, n in enumerate(notes):
                word = str(verse[j]) if j < len(verse) else "_"
                if word == "_" and (not sung or starts[k] + n["at"]
                                    > sung[-1]["at"] + sung[-1]["beats"] + 0.1):
                    continue             # nothing to carry on after a rest
                sung.append({"midi": n["midi"] + up, "word": word or "_",
                             "at": starts[k] + n["at"]
                             + (pickup if k == 0 else 0),
                             "beats": n["beats"], "pass": turn})
    lines = _cut_lines(sung, project.bpm)

    # --- sections: as printed, else intro / verse per time through
    cuts: dict[float, str] = {}
    for k, (i, turn) in enumerate(order):
        name = str(bars[i].get("section") or "").strip()
        if name:
            cuts[starts[k]] = name
    if not cuts:
        first_word = lines[0][0]["at"] if lines else None
        verse_no = 0
        for k, (i, turn) in enumerate(order):
            begins = starts[k]
            if first_word is not None and begins <= first_word \
                    < begins + bars[i]["beats"]:
                verse_no += 1
                cuts[begins] = f"Verse {verse_no}"
            elif k and turn != order[k - 1][1] and first_word is not None \
                    and begins > first_word:
                verse_no += 1
                cuts[begins] = f"Verse {verse_no}"
    cuts.setdefault(0.0, "Intro" if lines and lines[0][0]["at"] >= bpb
                    else "Verse 1" if lines else "Part 1")
    marks = sorted(cuts.items())
    end_bar = max(1, int(-(-total // bpb)))
    seen: dict[str, int] = {}
    for (at, name), nxt in zip(marks, [m[0] for m in marks[1:]] + [None]):
        a = round(at / bpb)
        b = end_bar if nxt is None else round(nxt / bpb)
        if b <= a:
            continue
        seen[name] = seen.get(name, 0) + 1
        label = name if seen[name] == 1 else f"{name} {seen[name]}"
        project.sections.append(Section(name=label, start_bar=a,
                                        length_bars=b - a, energy=0.5))

    def section_at(beat: float) -> Section:
        bar = int((beat + 0.02) // bpb)
        return next((s for s in reversed(project.sections)
                     if s.start_bar <= bar), project.sections[0])

    def add_notes(track: Track, notes: list[NoteEvent]) -> None:
        """Song beats -> one clip per section."""
        for section in project.sections:
            a = section.start_bar * bpb
            mine = [n for n in notes if section_at(n.start_beat) is section]
            if not mine:
                continue
            for n in mine:
                n.start_beat = round(max(0.0, n.start_beat - a), 4)
            track.clips.append(Clip(
                section_id=section.id, start_beat=a,
                duration_beats=section.length_bars * bpb, note_events=mine))

    # --- chords, for the instruments that are added later
    last = None
    for k, (i, _turn) in enumerate(order):
        for symbol, beat_in in bars[i]["chords"]:
            if chords.pitch_classes(symbol) is None:
                continue
            at = starts[k] + float(beat_in or 0)
            section = section_at(at)
            if last is not None and not section.chords \
                    and at > section.start_bar * bpb + 0.05:
                section.chords.append(SectionChord(symbol=last, beat=0))
            section.chords.append(SectionChord(
                symbol=str(symbol), beat=round(at - section.start_bar * bpb, 4)))
            last = str(symbol)
    carried = None
    for section in project.sections:       # a chord that sounds on
        if not section.chords and carried:
            section.chords = [SectionChord(symbol=carried)]
        carried = section.chords[-1].symbol if section.chords else carried

    # --- the instruments
    groups = dict(_names(reading))
    if singer is not None and not has_words:
        groups["tune"] = (str(singer.get("name") or "Melody"),
                          [{**singer, "instrument": "synth"}])
    for name, parts in groups.values():
        kind = parts[0].get("instrument") or "piano"
        track_type, program = INSTRUMENTS.get(kind, ("keys", 0))
        track = Track(name=name, track_type=track_type)
        track.instrument_config.program = program
        track.instrument_config.is_drum_kit = track_type == "drums"
        notes: list[NoteEvent] = []
        for part in parts:
            up = int(part.get("transpose") or 0) if kind != "drums" else 0
            played = play_through(reading, part,
                                  [(bars[i], -1) for i, _ in order])
            for k, here in enumerate(played):
                for n in here:
                    at = starts[k] + n["at"] + (pickup if k == 0 else 0)
                    strong = n["at"] % bpb < 0.05
                    notes.append(NoteEvent(
                        midi_note=max(0, min(127, n["midi"] + up)),
                        start_beat=at, duration_beats=max(n["beats"], 0.05),
                        velocity=88 if strong else 80 if n["at"] % 1 < 0.05
                        else 74))
        # two voices on the same note are one key of the piano
        unique: dict[tuple, NoteEvent] = {}
        for n in notes:
            key = (n.midi_note, round(n.start_beat, 2))
            if key not in unique or unique[key].duration_beats \
                    < n.duration_beats:
                unique[key] = n
        if unique:
            project.tracks.append(track)
            add_notes(track, sorted(unique.values(),
                                    key=lambda n: (n.start_beat, n.midi_note)))

    if lines:
        vocal = Track(name="Lead Vocal", track_type="lead_vocal")
        project.tracks.append(vocal)
        notes = []
        for line in lines:
            # a line belongs to the section it starts in
            pieces: list[list[dict]] = []
            for n in line:
                same = pieces and section_at(pieces[-1][0]["at"]) \
                    is section_at(n["at"])
                if same or (pieces and (n["word"] == "_" or
                                        pieces[-1][-1]["word"].endswith("-"))):
                    pieces[-1].append(n)
                else:
                    pieces.append([n])
            for piece in pieces:
                text = _line_text([n["word"] for n in piece])
                if text:
                    project.lyrics.lines.append(LyricsLine(
                        section_id=section_at(piece[0]["at"]).id, text=text))
            notes += [NoteEvent(
                midi_note=max(0, min(127, n["midi"])), start_beat=n["at"],
                duration_beats=max(n["beats"] * 0.97, 0.05), velocity=100,
                lyric_syllable=n["word"].rstrip("-") or n["word"])
                for n in line]
        add_notes(vocal, notes)

    doubts = [bars[i].get("n", i + 1) for i in reading.get("doubts", [])
              if i < len(bars)]
    if doubts:
        warnings.append("check these bars against the paper: "
                        + ", ".join(str(n) for n in doubts))
    if len({b["beats"] for b in bars}) > 1:
        warnings.append("the time signature changes in this piece; the bar "
                        "lines in the studio do not move along with it")
    return warnings


# --- chord sheets --------------------------------------------------------------

def _bars_per_chord(groups: list[int], bpm: float, bpb: float) -> float:
    """How long a chord lasts, so that the words under it can be sung. Short
    enough to keep the song moving."""
    counts = sorted(g for g in groups if g)
    if not counts:
        return 1.0
    busy = counts[min(int(len(counts) * 0.85), len(counts) - 1)]
    second = bpm / 60
    for length in (0.5, 1.0, 2.0, 4.0):
        if (busy * 0.21 + 0.1) * second <= length * bpb:
            return length
    return 4.0


def _tune(project: SongProject, cells: list[dict]) -> list[NoteEvent]:
    """Words on chords: the syllable under a chord starts with it, and words
    before the next chord lead up to it. The tune of a chord change is the
    same every time it returns."""
    scale = music_gen.scale_notes(project.key)
    second = project.bpm / 60
    language = project.lyrics.language
    notes: list[NoteEvent] = []
    pitch = None
    for c, cell in enumerate(cells):
        # what is sung from the chord on, and what leads to the next one
        runs: list[list[tuple[str, bool]]] = [[], []]
        now = 1 if cell["lead"] else 0
        goes_on = not any(ends for _, ends in cell["words"])
        for word, ends in cell["words"]:
            stress = lyric_text.line_stresses(word, language)
            runs[now] += [(s, stress[k] if k < len(stress) else True)
                          for k, s in enumerate(lyric_text.line_syllables(word))]
            if ends or goes_on:
                # in the middle of a line the first word is held, rather than
                # the "a" or "the" before the next chord
                now = 1
        size = len(runs[0]) + len(runs[1])
        if not size:
            continue
        room = cell["beats"]
        breath = 0.3 * second if runs[0] and runs[1] and not goes_on else 0.0
        grid = next((g for g in (1.0, 0.5, 0.25) if g <= 0.5 * second * 1.05
                     and size * g + breath <= room),
                    room / (size + 0.5))
        # fast words, and room left: the stressed syllables take their time
        steps = [[grid] * len(run) for run in runs]
        if grid < 0.27 * second:
            left = int((room - breath - size * grid) / grid + 0.01)
            order = [(not strong, r, k) for r, run in enumerate(runs)
                     for k, (_, strong) in enumerate(run)
                     if (r, k) != (0, len(runs[0]) - 1)]
            for _, r, k in sorted(order)[:max(left, 0)]:
                steps[r][k] += grid
        times = [sum(steps[0][:k]) for k in range(len(runs[0]))]
        lead = room - sum(steps[1])
        times += [lead + sum(steps[1][:k]) for k in range(len(runs[1]))]

        pcs = chords.pitch_classes(cell["symbol"]) or [scale[0]]
        rng = random.Random(f"{project.lyrics.tune}:"
                            f"{cells[c - 1]['symbol'] if c else ''}>"
                            f"{cell['symbol']}:{cell['kind']}")
        center = 64 + (3 if cell["kind"] == "chorus" else 0)
        reach = range(center - 7, center + 10)
        tones = [m for m in reach if m % 12 in pcs[:4]]
        ladder = [m for m in reach if m % 12 in scale or m % 12 in pcs]
        begin = min(tones, key=lambda m: abs(
            m - (center + rng.choice([-3, 0, 2, 4]))))
        shape = rng.choice([(0, 2, 4, 2), (0, 3, 1, -1), (0, -1, 2, 4),
                            (0, 1, 3, 5), (0, 4, 2, 0)])
        for k, (text, strong) in enumerate(runs[0] + runs[1]):
            along = k / max(size - 1, 1) * (len(shape) - 1)
            a = int(along)
            b = min(a + 1, len(shape) - 1)
            goal = begin + shape[a] + (shape[b] - shape[a]) * (along - a) \
                + (0 if strong or k == 0 else rng.choice([-1, 0, 1]))
            last = k == len(runs[0]) - 1
            choice = tones if k == 0 or last else ladder
            if pitch is not None and k:
                choice = [m for m in choice if abs(m - pitch) <= 5] or choice
            pitch = min(choice, key=lambda m: (abs(m - goal), m))
            nxt = times[k + 1] if k + 1 < size else room
            end = min(nxt - (breath if last and runs[1] else 0),
                      times[k] + 2.2 * second)
            if last and not runs[1]:
                end = min(end, room - 0.25 * second)
            notes.append(NoteEvent(
                midi_note=pitch, start_beat=round(cell["at"] + times[k], 4),
                duration_beats=round(max(end - times[k], 0.12) * 0.96, 4),
                velocity=104 if strong else 94, lyric_syllable=text))
    return notes


def _singable(word: str) -> str:
    """"hhhhheeeeaaaad" is a held "head"."""
    if re.search(r"([^\W\d_])\1{2,}", word):
        return re.sub(r"([^\W\d_])\1{2,}", r"\1", word)
    return word


def _from_chords(reading: dict, project: SongProject) -> list[str]:
    capo = int(reading.get("capo") or 0)
    if capo:
        project.key = chords.transpose_key(project.key, capo)
    flats = chords.uses_flats(project.key)
    bpb = project.beats_per_bar
    warnings: list[str] = []

    # every chord with the words that are sung from it on
    built = []
    symbol = None
    for s in reading.get("sections") or []:
        cells: list[dict] = []
        lines = []
        for line in s.get("lines") or []:
            words = [_singable(w) for w in str(line.get("text") or "").split()]
            lines.append(" ".join(words))
            changes: dict[int, list[str]] = {}
            for c in line.get("chords") or []:
                if isinstance(c, list) and len(c) == 2 \
                        and chords.pitch_classes(c[0]):
                    where = max(0, min(int(c[1] or 0), len(words)))
                    changes.setdefault(where, []).append(
                        chords.transpose(c[0], capo, flats))
                elif isinstance(c, list) and c:
                    warnings.append(f"unreadable chord {c[0]!r}")
            for w in range(len(words) + 1):
                for new in changes.get(w, []):
                    symbol = new
                    cells.append({"symbol": new, "words": [], "lead": False})
                if w < len(words):
                    if not cells:
                        # words before the first chord lead up to it
                        cells.append({"symbol": symbol, "words": [],
                                      "lead": True})
                    cells[-1]["words"].append((words[w], w == len(words) - 1))
        if cells:
            built.append((str(s.get("name") or f"Part {len(built) + 1}"),
                          cells, [x for x in lines if x]))
    if not built:
        return ["no chords or words were found"]
    first = next((c["symbol"] for _, cells, _ in built for c in cells
                  if c["symbol"]), "C")

    def size(cell: dict) -> int:
        return sum(lyric_text.syllable_count(w) for w, _ in cell["words"])
    try:
        length = float(reading.get("beats_per_chord") or 0)
    except (TypeError, ValueError):
        length = 0.0
    if not 0.5 <= length <= 16:
        length = bpb * _bars_per_chord(
            [size(c) for _, cells, _ in built for c in cells],
            project.bpm, bpb)

    second, bar = project.bpm / 60, 0
    everything: list[tuple[Section, list[dict]]] = []
    for name, cells, lines in built:
        at = 0.0
        kind = "chorus" if re.search(r"chorus|refrein|refrain", name, re.I) \
            else "verse"
        for cell in cells:
            cell["symbol"] = cell["symbol"] or first
            cell["kind"] = kind
            need = (size(cell) * 0.16 + 0.2) * second
            cell["beats"] = min(length, bpb) if cell["lead"] else length
            while cell["beats"] < need:
                cell["beats"] += min(length, bpb)
            cell["at"] = at
            at += cell["beats"]
        bars = max(1, int(-(-at // bpb)))
        cells[-1]["beats"] += bars * bpb - at
        section = Section(
            name=name, start_bar=bar, length_bars=bars,
            energy=0.9 if kind == "chorus" else 0.6,
            chords=[SectionChord(symbol=c["symbol"], beat=c["at"])
                    for c in cells])
        bar += bars
        project.sections.append(section)
        everything.append((section, cells))
        for text in lines:
            project.lyrics.lines.append(LyricsLine(section_id=section.id,
                                                   text=text))

    prof = genres.genre_profile(project)
    band = {"rock": ["drums", "bass", "guitar"],
            "country": ["drums", "bass", "guitar"],
            "ballad": ["drums", "bass", "keys", "guitar"],
            "ambient": ["bass", "keys", "strings"]}.get(
        prof.family, ["drums", "bass", "guitar", "keys"])
    for kind in band:
        track = Track(name=kind.title(), track_type=kind)
        track.instrument_config.is_drum_kit = kind == "drums"
        for section in project.sections:
            track.clips.append(
                music_gen.generate_drums(project, section) if kind == "drums"
                else music_gen.generate_bassline(project, section)
                if kind == "bass"
                else music_gen.generate_chords(project, section, kind))
        project.tracks.append(track)
    if project.lyrics.lines:
        vocal = Track(name="Lead Vocal", track_type="lead_vocal")
        for section, cells in everything:
            notes = _tune(project, cells)
            if notes:
                vocal.clips.append(Clip(
                    section_id=section.id, start_beat=section.start_bar * bpb,
                    duration_beats=section.length_bars * bpb,
                    note_events=notes))
        project.tracks.append(vocal)
        warnings.append("a chord sheet does not show the melody: the chords "
                        "and words are from the sheet, the tune is new")
    return warnings


def build(reading: dict, title: str = "", style: str = "",
          asset_id: str = "") -> tuple[SongProject, list[str]]:
    """The song, and what the user should know about it."""
    time = str(reading.get("time_signature") or "4/4")
    if not re.fullmatch(r"[1-9]\d?/(1|2|4|8|16)", time):
        time = "4/4"
    try:
        bpm = float(reading.get("bpm") or 0)
    except (TypeError, ValueError):
        bpm = 0.0
    guessed = not 20 < bpm < 400
    project = SongProject(
        title=str(reading.get("title") or "").strip() or title or "Song",
        style=style or str(reading.get("style") or ""),
        bpm=100.0 if guessed else bpm, time_signature=time,
        key=str(reading.get("key") or "C major"),
        source_assets=[asset_id] if asset_id else [])
    language = str(reading.get("language") or "")[:2].lower()
    if language in ("en", "nl", "fr", "de"):
        project.lyrics.language = language
    notes = [str(n) for n in reading.get("notes") or []]
    notes += (_from_notation if reading.get("kind") == "notation"
              else _from_chords)(reading, project)
    if guessed or reading.get("bpm_printed") is False:
        notes.append(f"no tempo is printed; {project.bpm:g} bpm was chosen")
    return project, notes
