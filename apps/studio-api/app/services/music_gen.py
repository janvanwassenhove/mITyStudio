"""Algorithmic music generators — production-quality pass.

What makes these sound like parts instead of patterns:
- a real genre engine (services/genres.py): token-matched style families
  with per-genre groove templates, swing, chord colour and progressions —
  bossa, funk, reggae, trap, country, synthwave... each audibly distinct
- tempo awareness: hat subdivision, fill density and pattern density derive
  from project.bpm, not just from section energy
- humanized timing (±8 ms swing-aware jitter) and velocity contours
- chord voicings with inversions chosen by voice-leading distance
- guitar strums, power chords, reggae skanks, funk stabs, pads
- drum grooves with accents, ghost notes, fills and section crashes
- bass lines per genre (driving 8ths, walking jazz, bossa root-fifth,
  syncopated funk 16ths, one-drop reggae, long 808s)
- melodies built from a repeated 2-bar motif with variations, phrase
  arcs that resolve to chord tones, and breaths between phrases

Seeded randomness keeps every (project, section) render reproducible.
"""
from __future__ import annotations

import itertools
import math
import random
import re

from ..models.song import Clip, NoteEvent, Section, SongProject, midi_to_pitch_name
from . import chords as chord_symbols
from . import lyric_text
from .genres import GenreProfile, genre_profile, profile_for

_NOTE_OFFSETS = {"C": 0, "C#": 1, "Db": 1, "D": 2, "D#": 3, "Eb": 3, "E": 4,
                 "F": 5, "F#": 6, "Gb": 6, "G": 7, "G#": 8, "Ab": 8, "A": 9,
                 "A#": 10, "Bb": 10, "B": 11}

MAJOR_SCALE = [0, 2, 4, 5, 7, 9, 11]
MINOR_SCALE = [0, 2, 3, 5, 7, 8, 10]

# GM drum notes
KICK, SNARE, RIM, HAT_CLOSED, HAT_PEDAL, HAT_OPEN = 36, 38, 37, 42, 44, 46
CRASH, RIDE, TOM_LO, TOM_MID, TOM_HI = 49, 51, 45, 47, 50


def parse_key(key: str) -> tuple[int, bool]:
    """(root 0-11, is it minor) for "Ab major", "F#m", "D min"..."""
    m = re.match(r"\s*([A-Ga-g][#b]?)\s*(.*)$", key.strip())
    if not m:
        return 0, False
    root = _NOTE_OFFSETS.get(m.group(1)[0].upper() + m.group(1)[1:], 0)
    kind = m.group(2).lower()
    return root, kind.startswith("m") and not kind.startswith("maj")


def scale_notes(key: str) -> list[int]:
    root, minor = parse_key(key)
    return [(root + off) % 12 for off in (MINOR_SCALE if minor else MAJOR_SCALE)]


def chord_progression(key: str, style: str, bars: int) -> list[list[int]]:
    """One chord (list of pitch classes, root first) per bar, using the
    genre profile's progression and chord colour."""
    root, minor = parse_key(key)
    scale = MINOR_SCALE if minor else MAJOR_SCALE
    prof = profile_for(style)

    def triad(degree: int, seventh: bool = False) -> list[int]:
        pcs = [(root + scale[(degree + i) % 7]) % 12 for i in (0, 2, 4)]
        if seventh:
            pcs.append((root + scale[(degree + 6) % 7]) % 12)
        return pcs

    degrees = prof.degrees_minor if minor else prof.degrees_major
    return [triad(degrees[i % len(degrees)], prof.seventh)
            for i in range(bars)]


def known_harmony(section: Section) -> list[tuple[float, list[int], int]]:
    """(beat, notes with the root first, bass note) for each written chord."""
    out = []
    for c in sorted(section.chords, key=lambda c: c.beat):
        pcs = chord_symbols.pitch_classes(c.symbol)
        if pcs:
            out.append((c.beat, pcs, chord_symbols.bass_note(c.symbol)))
    return out


def _chord_at(harmony: list, beat: float) -> tuple[list[int], int]:
    """The chord that sounds then; before the first one, that first one."""
    now = harmony[0]
    for change in harmony:
        if change[0] > beat + 0.06:
            break
        now = change
    return now[1], now[2]


def section_chords(project: SongProject, section: Section,
                   bass: bool = False) -> list[list[int]]:
    """One chord per bar, root first: the written harmony when the section
    has one, else the genre's own. For the bass a chord like C/G starts on G."""
    harmony = known_harmony(section)
    if not harmony:
        return chord_progression(project.key, project.style.lower(),
                                 section.length_bars)
    out = []
    for bar in range(section.length_bars):
        pcs, low = _chord_at(harmony, bar * project.beats_per_bar)
        out.append([low] + [p for p in pcs if p != low]
                   if bass and low != pcs[0] else pcs)
    return out


def _follow_changes(project: SongProject, section: Section,
                    notes: list[NoteEvent], bass: bool = False) -> None:
    """The patterns think in whole bars. Where the written harmony changes
    within a bar, move the notes from there on to the new chord, and strike
    long notes again."""
    harmony = known_harmony(section)
    bpb = project.beats_per_bar
    if not any(beat % bpb > 0.06 for beat, _, _ in harmony):
        return
    per_bar = section_chords(project, section, bass)

    def chord(beat: float) -> list[int]:
        pcs, low = _chord_at(harmony, beat)
        return [low] + [p for p in pcs if p != low] \
            if bass and low != pcs[0] else pcs

    def moved(midi: int, old: list[int], new: list[int]) -> int:
        if midi % 12 not in old:
            return midi                  # a step towards the next chord
        pc = new[min(old.index(midi % 12), len(new) - 1)]
        return _nearest_octave(pc, midi)

    for n in list(notes):
        old = per_bar[min(int((n.start_beat + 0.06) // bpb), len(per_bar) - 1)]
        written, end = n.midi_note, n.start_beat + n.duration_beats
        n.midi_note = moved(written, old, chord(n.start_beat))
        n.pitch = midi_to_pitch_name(n.midi_note)
        last = n
        for beat, _, _ in harmony:
            if last.start_beat + 0.2 < beat < end - 0.4:
                pitch = moved(written, old, chord(beat))
                if pitch == last.midi_note:
                    continue
                last.duration_beats = round(beat - last.start_beat, 4)
                last = NoteEvent(midi_note=pitch, start_beat=beat,
                                 duration_beats=round(end - beat, 4),
                                 velocity=last.velocity)
                notes.append(last)
    notes.sort(key=lambda n: n.start_beat)


def _rng(project: SongProject, section: Section, salt: str) -> random.Random:
    return random.Random(f"{project.id}:{section.id}:{salt}")


def _section_arc(pos: float) -> float:
    """Velocity multiplier across a section (pos 0..1).

    A section that sits at one intensity for eight bars reads as a loop, not
    a performance. Players settle in just after the downbeat and push toward
    the hand-over, so shape every part that way: ~8% under at the start,
    ~8% over by the end. Subtle on any single note, clearly audible as a
    build across the section.
    """
    return 0.92 + 0.16 * (max(0.0, min(1.0, pos)) ** 1.4)


def _note(notes: list[NoteEvent], midi: int, beat: float, dur: float, vel: int,
          rng: random.Random, length_beats: float, jitter: float = 0.02,
          syllable: str = "") -> None:
    """Humanized note append: timing jitter, velocity variation and the
    section's dynamic arc."""
    beat = max(0.0, beat + rng.uniform(-jitter, jitter))
    if beat >= length_beats - 0.01:
        return
    dur = min(dur, length_beats - beat)
    vel = int(round(vel * _section_arc(beat / max(length_beats, 1e-6))))
    vel = max(20, min(127, vel + rng.randint(-6, 6)))
    notes.append(NoteEvent(midi_note=max(0, min(127, midi)), start_beat=round(beat, 4),
                           duration_beats=round(max(dur, 1 / 32), 4),
                           velocity=vel, lyric_syllable=syllable))


# --------------------------------------------------------------------------
# DRUMS
# --------------------------------------------------------------------------

def _hat_subdivision(prof: GenreProfile, bpm: float, energy: float) -> float:
    """Hat step in beats — tempo-aware: fast songs get 8ths (16ths would
    blur), slow songs earn 16ths, mid tempo follows section energy."""
    if prof.groove == "funk":
        return 0.5 if bpm >= 140 else 0.25
    if prof.groove in ("halftime", "sparse"):
        return 0.5
    if bpm >= 150:
        return 0.5
    if bpm <= 88:
        return 0.25
    return 0.25 if energy > 0.75 else 0.5


def generate_drums(project: SongProject, section: Section) -> Clip:
    bpb = project.beats_per_bar
    length = section.length_bars * bpb
    prof = genre_profile(project)
    groove = prof.groove
    bpm = float(project.bpm or 110)
    energy = section.energy
    rng = _rng(project, section, "drums")
    notes: list[NoteEvent] = []

    def hit(n: int, b: float, v: int, d: float = 0.2, j: float = 0.012) -> None:
        _note(notes, n, b, d, v, rng, length, j)

    def sw(b: float) -> float:
        """Swing: delay offbeat 8ths by the profile's swing amount."""
        return b + (prof.swing if abs(b % 1 - 0.5) < 0.01 else 0.0)

    hat_step = _hat_subdivision(prof, bpm, energy)
    # tempo-aware fill density: very fast songs fill half as often
    fill_every = 8 if bpm >= 168 else 4
    quiet = groove in ("sparse", "bossa", "reggae", "swing")

    for bar in range(section.length_bars):
        base = bar * bpb
        is_fill_bar = (bar % fill_every == fill_every - 1) \
            and energy > (0.6 if quiet else 0.35) and section.length_bars >= 4
        fill_start = bpb - 1.0 if is_fill_bar else bpb + 1  # last beat of fill bars

        # kick/snare skeleton per groove template
        if groove == "rock":
            for b in range(int(bpb)):
                hit(KICK, base + b, 112)
            hit(SNARE, base + 1, 116)
            hit(SNARE, base + 3, 118)
            if energy > 0.6 and rng.random() < 0.4:
                hit(KICK, base + 2.5, 96)   # push into beat 3
        elif groove == "four_floor":
            for b in range(int(bpb)):
                hit(KICK, base + b, 122, j=0.004)
                hit(HAT_OPEN, base + b + 0.5, 60 + int(30 * energy), 0.3)
            hit(SNARE, base + 1, 100)
            hit(SNARE, base + 3, 102)
        elif groove == "swing":
            # ride swing pattern, cross-stick on 2 & 4, feathered kick
            # "ding, ding-a-ding": the skip note comes after 2 and 4 only
            for b in range(int(bpb)):
                hit(RIDE, base + b, 76 if b % 2 else 66)
                if b % 2:
                    hit(RIDE, base + sw(b + 0.5), 52)
                    hit(HAT_PEDAL, base + b, 62)
                hit(KICK, base + b, 34)
            if energy <= 0.6:
                hit(RIM, base + bpb - 1, 66)
            else:       # the snare talks back, never twice the same
                for b in (0.5, 1.5, 2.5, 3.5):
                    if b < bpb and rng.random() < 0.28:
                        hit(SNARE, base + sw(b), rng.randint(38, 64), 0.1)
                if rng.random() < 0.25:
                    hit(KICK, base + sw(3.5 if bpb >= 4 else 1.5), 84)
        elif groove == "bossa":
            # surdo-style kick: 1 and the "and of 2", repeated on 3
            hit(KICK, base + 0, 98, j=0.006)
            hit(KICK, base + 1.5, 88, j=0.006)
            hit(KICK, base + 2, 96, j=0.006)
            hit(KICK, base + 3.5, 86, j=0.006)
            # rim clave (3-2 son) across two bars
            clave = (0.0, 1.5, 3.0) if bar % 2 == 0 else (1.0, 2.0)
            for c in clave:
                hit(RIM, base + c, 74, 0.15)
        elif groove == "funk":
            hit(KICK, base + 0, 116)
            if rng.random() < 0.6:
                hit(KICK, base + 0.75, 92)
            hit(KICK, base + 2.5, 104)
            if energy > 0.5 and rng.random() < 0.5:
                hit(KICK, base + 3.25, 90)
            hit(SNARE, base + 1, 112)
            hit(SNARE, base + 3, 114)
            for g in (1.75, 2.25, 3.75):        # ghosted snare 16ths
                if rng.random() < 0.45:
                    hit(SNARE, base + g, 34, 0.08)
        elif groove == "reggae":
            # one drop: kick + cross-stick together on beat 3, bar 1 empty
            hit(KICK, base + 2, 108)
            hit(RIM, base + 2, 96)
            if energy > 0.5 and rng.random() < 0.3:
                hit(KICK, base + 0, 68)         # occasional pickup
        elif groove == "halftime":
            # trap/hip-hop: snare on 3 only; syncopated sparse kicks
            hit(KICK, base + 0, 118)
            if rng.random() < 0.55:
                hit(KICK, base + rng.choice([0.75, 1.25, 1.75]), 96)
            hit(SNARE, base + 2, 116)
            if energy > 0.6 and rng.random() < 0.35:
                # trap hat roll into the next bar
                for i in range(4):
                    hit(HAT_CLOSED, base + 3.5 + i * 0.125, 58 + i * 8, 0.06)
        elif groove == "train":
            # country train beat: kick 1&3, snare 2&4 with 8th drive
            hit(KICK, base + 0, 108)
            hit(KICK, base + 2, 104)
            hit(SNARE, base + 1, 104)
            hit(SNARE, base + 3, 106)
            if energy > 0.5:
                hit(SNARE, base + 1.5, 52, 0.1)
                hit(SNARE, base + 3.5, 52, 0.1)
        elif groove == "sparse":
            # ballad/ambient: minimal motion, let the song breathe
            hit(KICK, base + 0, 92)
            if energy > 0.3:
                hit(RIM, base + 2, 70)
            if energy > 0.55:
                hit(KICK, base + 2.5, 74)
        else:  # pop / default backbeat
            hit(KICK, base + 0, 112)
            if energy > 0.4:
                hit(KICK, base + 2.5, 92)
            if rng.random() < 0.35:
                hit(KICK, base + 3.5, 84)
            hit(SNARE, base + 1, 110)
            hit(SNARE, base + 3, 112)
            # ghost snares
            if energy > 0.5 and rng.random() < 0.5:
                hit(SNARE, base + rng.choice([1.75, 3.75]), 38, 0.1)

        # hats — grooves with their own top pattern skip these
        if groove in ("rock", "pop", "funk", "train", "halftime"):
            b = 0.0
            while b < bpb - 0.01:
                on_beat = abs(b - round(b)) < 0.01
                vel = (78 if on_beat else 56) + int(22 * energy)
                if base + b < base + fill_start:
                    hit(HAT_CLOSED, base + sw(b), vel, 0.12)
                b += hat_step
            if energy > 0.55 and groove != "halftime" and rng.random() < 0.5:
                hit(HAT_OPEN, base + bpb - 0.5, 74, 0.4)  # open-hat push
        elif groove == "bossa":
            b = 0.0
            while b < bpb - 0.01:   # light shaker 8ths
                on_beat = abs(b - round(b)) < 0.01
                hit(HAT_CLOSED, base + b, (58 if on_beat else 44)
                    + int(14 * energy), 0.1, 0.02)
                b += 0.5
        elif groove == "reggae":
            for b in range(int(bpb)):   # offbeat skank hats
                hit(HAT_CLOSED, base + b + 0.5, 72 + int(12 * energy), 0.12)
        elif groove == "sparse" and energy > 0.4:
            for b in range(int(bpb)):   # soft quarter hats
                hit(HAT_CLOSED, base + b, 46 + int(16 * energy), 0.1)

        # fills: snare/tom run over the last beat of every fill bar
        if is_fill_bar:
            if groove == "swing":       # a soft triplet across the drums
                for i, n in enumerate((SNARE, TOM_HI, TOM_LO)):
                    hit(n, base + fill_start + i / 3, 66 + i * 8, 0.2)
            elif quiet:   # gentle two-note fill for laid-back grooves
                hit(SNARE, base + fill_start, 72, 0.2)
                hit(TOM_LO, base + fill_start + 0.5, 78, 0.3)
            else:
                fill_notes = rng.choice([
                    [SNARE, SNARE, TOM_HI, TOM_LO],
                    [SNARE, TOM_HI, TOM_MID, TOM_LO],
                    [SNARE, SNARE, SNARE, SNARE],
                    [TOM_HI, TOM_HI, TOM_MID, TOM_LO],
                ])
                for i, n in enumerate(fill_notes):
                    hit(n, base + fill_start + i * 0.25, 88 + i * 8, 0.2)

        # crash on section start and after every fill (laid-back grooves
        # only crash when the section really pushes)
        crash_ok = not quiet or energy > 0.6
        if crash_ok and (bar == 0
                         or (bar % fill_every == 0 and bar > 0 and energy > 0.5)):
            hit(CRASH, base, 104 if not quiet else 88, 1.2)

    return Clip(section_id=section.id, clip_type="midi",
                start_beat=section.start_bar * bpb,
                duration_beats=length, note_events=notes)


# --------------------------------------------------------------------------
# BASS
# --------------------------------------------------------------------------

def _nearest_octave(pc: int, around: int) -> int:
    """MIDI note with pitch class pc nearest to 'around'."""
    candidates = [pc + 12 * o for o in range(11) if 0 <= pc + 12 * o <= 127]
    return min(candidates, key=lambda n: abs(n - around))


def generate_bassline(project: SongProject, section: Section) -> Clip:
    bpb = project.beats_per_bar
    length = section.length_bars * bpb
    prof = genre_profile(project)
    energy = section.energy
    chords = section_chords(project, section, bass=True)
    rng = _rng(project, section, "bass")
    notes: list[NoteEvent] = []

    for bar, chord in enumerate(chords):
        base = bar * bpb
        root = _nearest_octave(chord[0], 38)          # around D2
        fifth = _nearest_octave(chord[1 % len(chord)], root + 5)
        next_chord = chords[(bar + 1) % len(chords)]
        next_root = _nearest_octave(next_chord[0], root)

        if prof.bass_style == "drive":
            # driving 8ths, accented downbeats, approach note into next bar
            for i in range(int(bpb * 2)):
                b = i * 0.5
                vel = 108 if b % 1 == 0 else 96
                pitch = root
                if b >= bpb - 0.5 and next_root != root:
                    pitch = next_root + (1 if next_root < root else -1)
                _note(notes, pitch, base + b, 0.46, vel, rng, length, 0.008)
            if energy > 0.7 and rng.random() < 0.3:
                _note(notes, root + 12, base + bpb - 0.5, 0.4, 100, rng, length)
        elif prof.bass_style == "walk":
            # walking quarter notes: root, chord tone, scale walk, approach
            walk = [root,
                    _nearest_octave(chord[2 % len(chord)], root),
                    fifth,
                    next_root + rng.choice([-1, 1, -2, 2])]
            for i, pitch in enumerate(walk[:int(bpb)]):
                _note(notes, pitch, base + i, 0.92, 92 + rng.randint(-4, 8),
                      rng, length, 0.015)
        elif prof.bass_style == "polka":
            # oompah: root on 1, the fifth below on 3
            _note(notes, root, base, 0.9, 106, rng, length, 0.008)
            if bpb >= 4:
                _note(notes, fifth, base + 2, 0.9, 100, rng, length, 0.008)
            if next_root != root:
                _note(notes, next_root + rng.choice([-2, -1, 1, 2]),
                      base + bpb - 0.5, 0.45, 86, rng, length, 0.008)
        elif prof.bass_style == "octave":
            # off-beat octave bounce
            for b in range(int(bpb)):
                _note(notes, root, base + b, 0.4, 106, rng, length, 0.005)
                _note(notes, root + 12, base + b + 0.5, 0.35, 92, rng, length, 0.005)
        elif prof.bass_style == "bossa":
            # classic bossa: root on 1 and 3, fifth on the "and of 2"/"of 4"
            _note(notes, root, base + 0, 1.35, 100, rng, length, 0.01)
            _note(notes, fifth, base + 1.5, 0.45, 88, rng, length, 0.01)
            _note(notes, root, base + 2, 1.35, 98, rng, length, 0.01)
            if next_root != root and rng.random() < 0.5:
                _note(notes, next_root + rng.choice([-2, -1, 1, 2]),
                      base + 3.5, 0.45, 86, rng, length, 0.01)
            else:
                _note(notes, fifth, base + 3.5, 0.45, 86, rng, length, 0.01)
        elif prof.bass_style == "funk":
            # syncopated 16ths with octave pops and dead-note feel
            _note(notes, root, base + 0, 0.3, 114, rng, length, 0.006)
            for off in (0.75, 1.5, 2.25, 2.75, 3.5):
                if rng.random() < 0.35 + 0.4 * energy:
                    pitch = root + 12 if rng.random() < 0.3 else root
                    _note(notes, pitch, base + off, 0.2, 96, rng, length, 0.006)
            _note(notes, fifth, base + 2, 0.3, 102, rng, length, 0.006)
            if next_root != root:
                _note(notes, next_root + rng.choice([-1, 1]),
                      base + bpb - 0.25, 0.2, 92, rng, length, 0.006)
        elif prof.bass_style == "reggae":
            # spacious one-drop bass: often rests on 1, melodic and calm
            if rng.random() < 0.55:
                _note(notes, root, base + 0.5, 0.9, 96, rng, length, 0.012)
            else:
                _note(notes, root, base + 0, 1.3, 96, rng, length, 0.012)
            _note(notes, _nearest_octave(chord[2 % len(chord)], root),
                  base + 2, 0.9, 92, rng, length, 0.012)
            _note(notes, root, base + 3, 0.7, 90, rng, length, 0.012)
        elif prof.bass_style == "half":
            # long 808-style roots; occasional slide into the next bar
            _note(notes, root, base + 0, 2.6, 106, rng, length, 0.006)
            if energy > 0.6 and rng.random() < 0.4:
                _note(notes, root, base + 2.75, 0.4, 92, rng, length, 0.006)
            if next_root != root and rng.random() < 0.5:
                _note(notes, next_root + (1 if next_root < root else -1),
                      base + 3.5, 0.45, 88, rng, length, 0.006)
        elif prof.bass_style == "sparse":
            # ballad: whole-note roots, fifth colour at higher energy
            _note(notes, root, base + 0, bpb * 0.95, 88, rng, length, 0.015)
            if energy > 0.5:
                _note(notes, fifth, base + 2, bpb * 0.45, 78, rng, length, 0.015)
        else:
            # pop: root on 1, syncopated pushes, fifth colour, approach note
            _note(notes, root, base + 0, 1.4, 104, rng, length)
            _note(notes, root, base + 1.5, 0.4, 90, rng, length)
            _note(notes, fifth if rng.random() < 0.5 else root, base + 2.5,
                  0.9, 96, rng, length)
            if next_root != root:
                _note(notes, next_root + rng.choice([-2, -1, 1, 2]),
                      base + bpb - 0.5, 0.45, 88, rng, length)
            elif rng.random() < 0.4:
                _note(notes, root + 12, base + bpb - 0.5, 0.4, 86, rng, length)

    _follow_changes(project, section, notes, bass=True)
    return Clip(section_id=section.id, clip_type="midi",
                start_beat=section.start_bar * bpb,
                duration_beats=length, note_events=notes)


# --------------------------------------------------------------------------
# CHORDS (guitar strums / keys voicings)
# --------------------------------------------------------------------------

def _voice_chord(pcs: list[int], prev: list[int] | None,
                 center: int = 60) -> list[int]:
    """Voice a chord around 'center', choosing the inversion with minimal
    movement from the previous voicing (voice leading)."""
    best: list[int] | None = None
    best_cost = 1e9
    for inversion in range(len(pcs)):
        order = pcs[inversion:] + pcs[:inversion]
        voiced = []
        cur = center - 6
        for pc in order:
            n = _nearest_octave(pc, max(cur + 1, center - 8))
            while voiced and n <= voiced[-1]:
                n += 12
            voiced.append(n)
            cur = n
        if prev:
            cost = sum(min(abs(a - b) for b in prev) for a in voiced)
        else:
            cost = abs(voiced[0] - center)
        if cost < best_cost:
            best_cost = cost
            best = voiced
    return best or [center]


def _chord_part(prof: GenreProfile, part: str) -> tuple[str, int]:
    """How this instrument plays the chords, and how much higher or lower.
    A band in which everyone plays the same notes sounds like one keyboard."""
    style = prof.chord_style
    if part == "strings":
        return "pad", 7
    if part == "brass":
        return "stab", 5
    if part == "guitar" and style in ("keys", "pad"):
        return ("quarters" if prof.groove == "swing" else "strum"), -5
    if prof.groove == "swing" and part in ("keys", ""):
        return "swing", 0
    if part in ("keys", "synth") and style == "power":
        return "keys", 0
    if part == "keys" and style in ("strum", "skank"):
        return "keys", 0
    return style, 0


def generate_chords(project: SongProject, section: Section,
                    part: str = "") -> Clip:
    """`part` is the kind of instrument (track type); each gets its own role
    in the band."""
    bpb = project.beats_per_bar
    length = section.length_bars * bpb
    prof = genre_profile(project)
    energy = section.energy
    chords = section_chords(project, section)
    style, shift = _chord_part(prof, part)
    rng = _rng(project, section, "chords" + (part if shift else ""))
    notes: list[NoteEvent] = []
    prev_voicing: list[int] | None = None

    for bar, chord in enumerate(chords):
        base = bar * bpb
        if style == "power":
            # power chords, palm-mute feel: root+5th+octave, driving 8ths
            root = _nearest_octave(chord[0], 45)
            stack = [root, root + 7, root + 12]
            for i in range(int(bpb * 2)):
                b = i * 0.5
                accent = 106 if b % 2 == 0 else 92
                dur = 0.4 if i < bpb * 2 - 1 else 0.9
                for j, n in enumerate(stack):
                    _note(notes, n, base + b + j * 0.006, dur, accent - j * 4,
                          rng, length, 0.006)
        elif style == "strum":
            # folk strum pattern D _ D U _ U D U with up-strums lighter
            voiced = _voice_chord(chord, prev_voicing, center=55 + shift)
            prev_voicing = voiced
            pattern = [(0.0, True), (1.0, True), (1.5, False), (2.5, False),
                       (3.0, True), (3.5, False)]
            for b, down in pattern:
                if b >= bpb:
                    continue
                order = voiced if down else list(reversed(voiced))
                for j, n in enumerate(order):
                    _note(notes, n, base + b + j * 0.012,
                          0.9 if down else 0.5, (96 if down else 78) - j * 3,
                          rng, length, 0.004)
        elif style == "skank":
            # reggae skank: short chord stabs on every offbeat
            voiced = _voice_chord(chord, prev_voicing, center=64 + shift)
            prev_voicing = voiced
            for b in range(int(bpb)):
                for j, n in enumerate(voiced):
                    _note(notes, n, base + b + 0.5 + j * 0.006, 0.22,
                          94 - j * 3 + int(8 * energy), rng, length, 0.006)
        elif style == "stab":
            # funk stabs: tight 16th hits leaving space for the rhythm section
            voiced = _voice_chord(chord, prev_voicing, center=64 + shift)
            prev_voicing = voiced
            stabs = [0.0, 1.75, 2.5]
            if energy > 0.6 and rng.random() < 0.5:
                stabs.append(3.25)
            for b in stabs:
                if b >= bpb:
                    continue
                for j, n in enumerate(voiced):
                    _note(notes, n, base + b + j * 0.005, 0.18,
                          102 - j * 3, rng, length, 0.005)
        elif style == "comp":
            # bossa comp: syncopated short chords (guitar-style comping)
            voiced = _voice_chord(chord, prev_voicing, center=60 + shift)
            prev_voicing = voiced
            pattern = [(0.0, 0.9), (1.5, 0.4), (2.0, 0.9), (3.5, 0.4)]
            for b, dur in pattern:
                if b >= bpb:
                    continue
                for j, n in enumerate(voiced):
                    _note(notes, n, base + b + j * 0.008, dur,
                          84 - j * 3 + int(10 * energy), rng, length, 0.008)
        elif style == "swing":
            # jazz piano: short chords around the beat, room for the others
            voiced = _voice_chord(chord, prev_voicing, center=62 + shift)
            prev_voicing = voiced
            late = 0.5 + prof.swing
            for b, dur in rng.choice((
                    [(0.0, 0.9), (1 + late, 0.35)],             # Charleston
                    [(late, 0.35), (2 + late, 0.6)],
                    [(1.0, 0.4), (2 + late, 0.9)],
                    [(1 + late, 1.2), (3 + late, 0.3)],
                    [(0.0, 0.35), (1 + late, 0.35), (3.0, 0.5)])
                    if energy >= 0.4 else ([(0.0, bpb * 0.9)],
                                           [(late, bpb * 0.7)])):
                if b >= bpb:
                    continue
                for j, n in enumerate(voiced):
                    _note(notes, n, base + b + j * 0.006, dur,
                          76 - j * 2 + int(16 * energy), rng, length, 0.01)
        elif style == "quarters":
            # swing guitar: a short, soft chord on every beat, 2 and 4 louder
            voiced = _voice_chord(chord, prev_voicing, center=60 + shift)
            prev_voicing = voiced
            for b in range(int(bpb)):
                for j, n in enumerate(voiced):
                    _note(notes, n, base + b + j * 0.01, 0.55,
                          (72 if b % 2 else 62) - j * 2 + int(8 * energy),
                          rng, length, 0.008)
        elif style == "pad":
            # sustained pad: one soft voicing per bar, slow-attack friendly
            voiced = _voice_chord(chord, prev_voicing, center=62 + shift)
            prev_voicing = voiced
            for j, n in enumerate(voiced):
                _note(notes, n, base + j * 0.01, bpb * 0.98,
                      68 - j * 2 + int(18 * energy), rng, length, 0.01)
        else:
            # keys: voice-led sustained chords; arpeggiate at low energy
            voiced = _voice_chord(chord, prev_voicing, center=62 + shift)
            prev_voicing = voiced
            if energy < 0.4:
                arp = voiced + [voiced[1]]
                step = bpb / len(arp)
                for i, n in enumerate(arp):
                    _note(notes, n, base + i * step, step * 1.6, 78, rng,
                          length, 0.01)
            else:
                hits = [(0.0, bpb * 0.6), (2.5, bpb - 2.5 + 0.4)] \
                    if bpb >= 4 else [(0.0, bpb)]
                for b, dur in hits:
                    for j, n in enumerate(voiced):
                        _note(notes, n, base + b + j * 0.008, dur,
                              88 - j * 3 + int(10 * energy), rng, length, 0.008)

    _follow_changes(project, section, notes)
    return Clip(section_id=section.id, clip_type="midi",
                start_beat=section.start_bar * bpb,
                duration_beats=length, note_events=notes)


# --------------------------------------------------------------------------
# MELODY
# --------------------------------------------------------------------------

from .lyric_text import line_syllables as _syllables  # noqa: E402


def _make_motif(rng: random.Random, bpb: float) -> list[tuple[float, float, int]]:
    """A 2-bar rhythmic/contour motif: (beat, duration, scale-degree step)."""
    rhythms = [
        [(0, 1), (1, 0.5), (1.5, 0.5), (2, 1.5), (4, 0.5), (4.5, 0.5),
         (5, 1), (6, 1.5)],
        [(0, 0.5), (0.5, 0.5), (1, 1), (2, 0.75), (2.75, 1.25), (4, 1),
         (5, 0.5), (5.5, 0.5), (6, 2)],
        [(0.5, 0.5), (1, 0.5), (1.5, 1.5), (3, 1), (4.5, 0.5), (5, 1),
         (6, 1.75)],
    ]
    rhythm = rng.choice(rhythms)
    contour: list[tuple[float, float, int]] = []
    step = 0
    for i, (b, d) in enumerate(rhythm):
        if b >= bpb * 2:
            continue
        if i == 0:
            move = 0
        elif i == len(rhythm) - 1:
            move = -step  # motif resolves home
        else:
            move = rng.choice([-2, -1, -1, 0, 1, 1, 2])
        step += move
        step = max(-4, min(6, step))
        contour.append((b, d, step))
    return contour


def _vocal_step(bpm: float, pace: float) -> float:
    """Length of a quick syllable in beats: the note value that comes closest
    to how fast people sing at this tempo."""
    want = 0.34 * pace * bpm / 60
    return min((0.25, 0.5, 1.0, 2.0), key=lambda s: abs(math.log(s / want)))


def _sung_rhythm(stresses: list[bool], step: float, room: float,
                 tempo_beats: float, hold: float,
                 rng: random.Random, syncopate: bool = False,
                 loud: bool = False) -> list[tuple[float, float]]:
    """(onset, length) in beats per syllable, from the start of the phrase.

    Speech rhythm on a musical grid: stressed syllables fall on the strong
    steps and get the longer notes, little words slip in between or lead in,
    and the last note is held."""
    n = len(stresses)
    first = stresses.index(True) if True in stresses else 0
    at = [i for i in range(first, n) if stresses[i]] or [first]
    # a stressed syllable with the weak ones after it fills whole strong steps
    size = [max(2, (b - a) + (b - a) % 2) for a, b in zip(at, [*at[1:], n])]
    # sung slower than spoken: some stressed syllables get more time
    want = round(tempo_beats * n / step)
    order = list(range(len(at) - 1))
    rng.shuffle(order)
    for g in order:
        if sum(size) + 2 > want:
            break
        size[g] += 2
    lead = first + first % 2            # weak syllables before the first beat
    if syncopate:
        # a full line of rap: some words come a step early, still on the grid
        for g in order:
            weak = [*at[1:], n][g] - at[g] - 1
            if (lead + sum(size)) * step <= room:
                break
            if size[g] > weak + 1:
                size[g] -= 1
    units: list[tuple[float, float]] = [(lead - first + i, 1)
                                        for i in range(first)]
    pos = lead
    for g, (a, b) in enumerate(zip(at, [*at[1:], n])):
        weak = b - a - 1
        units.append((pos, size[g] - weak))
        units.extend((pos + size[g] - weak + k, 1) for k in range(weak))
        pos += size[g]
    notes = [(o * step, d * step) for o, d in units]
    end = notes[-1][0] + hold
    if end > room:
        end = max(notes[-1][0] + step, min(end, room))
    notes[-1] = (notes[-1][0], end - notes[-1][0])
    if end > room * 1.25:
        # far too many words for these bars: nearly even, or the little words
        # become too short to sing
        strong, weak, last = (1.5, 0.8, 2.6) if loud else (1.4, 1.0, 1.6)
        weights = [strong if s else weak for s in stresses]
        weights[-1] = last
        notes, at_beat = [], 0.0
        for w in weights:
            notes.append((at_beat, w * room / sum(weights)))
            at_beat += notes[-1][1]
    elif end > room:                    # crowded: everything a bit faster
        notes = [(o * room / end, d * room / end) for o, d in notes]
    return notes


def _split_line(line: str, stresses: list[bool]) -> int:
    """Where a singer breathes halfway: after how many syllables. At a comma
    when there is one near the middle, else between two words, and not after a
    little word ("home and | think")."""
    words = lyric_text.line_words(line)
    total = sum(map(len, words))
    ends = list(itertools.accumulate(map(len, words)))
    commas = {len(lyric_text.line_syllables(line[:m.start()]))
              for m in re.finditer(r"[,;:.!?–-](?=\s)", line)}
    best = [e for e in ends if e in commas and 3 <= e <= total - 3] or \
        [e for e in ends if 3 <= e <= total - 3]
    weight = {e: any(stresses[e - len(w):e]) for e, w in zip(ends, words)}
    return min(best, key=lambda e: abs(e - total / 2)
               + (0 if weight[e] else 3)) if best else 0


def _vocal_kind(section: Section) -> str:
    """Choruses share their tune, and so do verses: "Refrein 2" = "Refrein"."""
    name = re.sub(r"\b(final|last|laatste|dernier|letzter?)\b", "",
                  section.name.lower())
    return re.sub(r"[\W\d_]+", "", name) or section.id


def _is_chorus(section: Section) -> bool:
    return bool(re.search(r"(?<!pre)(?<!pre[- ])(?<!voor)chorus|(?<!voor)(?<!voor[- ])refr",
                          section.name, re.I))


def _loud_shape(li: int, last_line: bool, chorus: bool):
    """The course of a shouted line, 0 = low and 1 = high, by how far it is.
    Every line another one: four times the same arch is what sounds flat."""
    if last_line or li % 4 == 3:
        return lambda x: 1 - x                      # from the top down home
    if li % 2:
        return lambda x: 1.0 if x < 0.75 else 0.5   # hammered on high notes
    if chorus:
        return lambda x: 0.3 + 0.7 * x              # up to a high held note
    return lambda x: min(1.0, 2.5 * x)              # quickly up, and there


def generate_vocal_melody(project: SongProject, section: Section,
                          lyrics_lines: list[str],
                          rap: bool = False,
                          harmony: bool = False,
                          pace: float = 1.0, loud: str | bool = "",
                          voice: str = "") -> Clip:
    """Singable vocal melody: exactly ONE note per syllable, so that every
    word lands on its own note.

    Sung lines follow the stress of the words, start with a lead-in where the
    words ask for one, breathe halfway when there is room, and end on a held
    note. The tune of a line depends on the kind of section, not on the
    section itself: a chorus that returns is the same tune, which is what a
    listener expects (and it is sung only once). Rap has the same feeling for
    the words, at the speed and with the small range of talking.

    `loud` puts a chorus well above the verse, with long last notes. For punk,
    rock and metal ("shouted") lines come in pairs without a breath between
    them; a "belted" song has a tune that comes back every second line, so
    that a room full of people has it at once."""
    bpb = project.beats_per_bar
    length = section.length_bars * bpb
    scale = scale_notes(project.key)
    chords = section_chords(project, section)
    notes: list[NoteEvent] = []

    lines = [(l, _syllables(l)) for l in lyrics_lines if _syllables(l)]
    if not lines:
        return Clip(section_id=section.id, clip_type="midi",
                    start_beat=section.start_bar * bpb,
                    duration_beats=length, note_events=[])

    slot = length / len(lines)          # beats available per line
    center = 65 if section.energy > 0.6 else 62
    chorus = _is_chorus(section)
    belted = loud == "belted" and not rap
    loud = bool(loud) and not rap
    if loud:
        # a tenor's shout, or a height at which everybody can join in
        center = (64 if chorus else 59) - (3 if belted else 0) \
            + (5 if voice == "female" else 0)
    pace = max(pace, 0.5)
    language = lyric_text.resolve_lyrics_language(project)
    step = _vocal_step(project.bpm, pace * (0.5 if rap else 1.0))
    beat_s = 60 / project.bpm
    kind = _vocal_kind(section)
    written = known_harmony(section)
    # every scale note a melody may use, low to high
    ladder = [m for m in range(center - 7, center + 11) if m % 12 in scale]

    swing = genre_profile(project).swing

    def swung(beat: float) -> float:
        """The voice swings along with the drums."""
        return beat + (swing if abs(beat % 1 - 0.5) < 0.01 else 0.0)

    def grid(beat: float) -> float:
        """Lines start on a beat, however the bars are divided over them."""
        return float(round(beat)) if slot >= 2 else beat

    for li, (line, syls) in enumerate(lines):
        tune = li % 2 if belted and li < len(lines) - 1 else li
        rng = random.Random(f"{project.id}:{kind}:{tune}:vocal"
                            + (f":{project.lyrics.tune}" if project.lyrics.tune
                               else ""))
        line_start = grid(li * slot)
        room = (length if li == len(lines) - 1 else grid((li + 1) * slot)) \
            - line_start
        n = len(syls)

        stresses = lyric_text.line_stresses(line, language)
        if len(stresses) != n:
            stresses = [i % 2 == 0 for i in range(n)]
        # about 0.42 s per syllable on average, held notes not counted;
        # rap goes at the speed of talking
        rate = (0.21 if rap else 0.42) * pace / beat_s
        # one breath of singing, or two halves when the bars leave room for it
        cut = _split_line(line, stresses) if n >= 6 \
            and room >= 1.7 * (n * rate + 1.5 / beat_s) else 0
        if cut and len(lyric_text.line_syllables(line)) == n:
            half = max(bpb, bpb * round(room / 2 / bpb))
            parts = [(0, cut, 0.0, min(half, room)), (cut, n, float(half), 0)]
        else:
            parts = [(0, n, 0.0, room)]
        for pi, (a, b, offset, space) in enumerate(parts):
            last = pi == len(parts) - 1
            if pi:
                # come back in on the next strong beat after a breath
                strong = bpb / 2 if bpb % 2 == 0 else float(bpb)
                free = notes[-1].start_beat + notes[-1].duration_beats \
                    - line_start + 0.35 / beat_s
                offset = min(offset, math.ceil(free / strong) * strong)
                space = room - offset
            breath = min(max(0.35 / beat_s, space * 0.12), space * 0.3) \
                if not rap else min(0.12 / beat_s, space * 0.1)
            if loud and not belted and last and li % 2 == 0 \
                    and li < len(lines) - 1:
                breath = min(0.12 / beat_s, space * 0.05)
            # with bars to spare the words are drawn out instead of leaving
            # a hole in the middle of the song
            hold = (0.4 if rap else 2.0 if last else 1.4) / beat_s
            if belted and li == len(lines) - 1:
                hold *= 1.5
            slow = max(rate, min(1.7 * rate,
                                 (0.8 * space - hold) / max(b - a, 1)))
            if rap:
                slow = min(slow, 1.2 * rate)
            rhythm = _sung_rhythm(stresses[a:b], step, space - breath, slow,
                                  hold, rng, syncopate=rap, loud=loud)
            # the tune: from a chord note up to a high point past the middle,
            # and down again; the line ends open or, every second line, home
            def chord_at(beat: float) -> list[int]:
                chord = _chord_at(written, beat)[0] if written \
                    else chords[int(beat // bpb) % len(chords)]
                # a borrowed chord brings its own notes along
                return [m for m in range(ladder[0], ladder[-1] + 1)
                        if m % 12 in {c % 12 for c in chord}]
            begin = line_start + offset
            low = min(chord_at(begin), key=lambda m: abs(m - center))
            top = low + rng.choice([4, 5, 7]) + (0 if pi == 0 else -2)
            size = b - a
            peak = max(1, round((size - 1) * rng.choice([0.5, 0.6, 0.7])))
            # the high point belongs to a word that matters
            peak = min((k for k in range(1, size) if stresses[a + k]),
                       key=lambda k: abs(k - peak), default=peak)
            home = _nearest_octave(scale[0], center)
            pitch = low
            course = _loud_shape(li, li == len(lines) - 1, chorus) \
                if loud and not belted else None
            if course:
                top = low + rng.choice([5, 7])
                pitch = min(chord_at(begin), key=lambda m: abs(
                    m - low - (top - low) * course(0)))
            for k in range(size):
                at, dur = rhythm[k]
                beat = begin + at
                line_shape = low + (top - low) * (
                    k / peak if k <= peak
                    else 1 - (k - peak) / max(size - 1 - peak, 1))
                if course:
                    line_shape = low + (top - low) * course(
                        k / max(size - 1, 1))
                if k == size - 1 and course:
                    choice, goal = chord_at(beat), line_shape
                    if li % 4 == 3 or li == len(lines) - 1:
                        goal = home
                elif k == size - 1:
                    choice = chord_at(beat)
                    goal = home if last and li % 2 else line_shape
                elif stresses[a + k]:
                    choice, goal = chord_at(beat), line_shape
                else:
                    choice, goal = ladder, line_shape + rng.choice([-1, 0, 1])
                # small steps are what makes a tune singable
                near = [m for m in choice if abs(m - pitch) <= 5] or \
                    [min(choice, key=lambda m: abs(m - pitch))]
                if rap:
                    # talking on the beat: weight on the words that matter,
                    # and the voice drops where a sentence ends
                    pitch = _nearest_octave(scale[0], center - 5)
                    if k == size - 1 and last:
                        pitch -= 3
                    elif stresses[a + k]:
                        pitch += rng.choice([2, 3, 3, 4] if k == peak
                                            else [1, 2, 2])
                    else:
                        pitch += rng.choice([-1, 0, 0])
                elif k:
                    pitch = min(near, key=lambda m: (abs(m - goal), m))
                start = swung(beat)
                _note(notes, pitch, start, (swung(beat + dur) - start) * 0.95,
                      92 + int(20 * section.energy)
                      + (6 if stresses[a + k] else 0),
                      rng, length, 0.012, syllable=syls[a + k])

    if harmony and not rap:
        # backing vocals sing a diatonic third above the lead instead of a
        # unison double (identical lines from two voices sound phasey)
        for n in notes:
            pc = n.midi_note % 12
            k = (scale.index(pc) if pc in scale
                 else min(range(7), key=lambda j: min((scale[j] - pc) % 12,
                                                      (pc - scale[j]) % 12)))
            n.midi_note = min(127, n.midi_note + (scale[(k + 2) % 7] - pc) % 12)
            n.velocity = max(20, n.velocity - 14)   # sit behind the lead

    return Clip(section_id=section.id, clip_type="midi",
                start_beat=section.start_bar * bpb,
                duration_beats=length, note_events=notes)


def generate_melody(project: SongProject, section: Section,
                    lyrics_lines: list[str] | None = None) -> Clip:
    bpb = project.beats_per_bar
    length = section.length_bars * bpb
    scale = scale_notes(project.key)
    chords = section_chords(project, section)
    rng = _rng(project, section, "melody")
    motif = _make_motif(rng, bpb)

    syllables: list[str] = []
    for line in (lyrics_lines or []):
        syllables.extend(_syllables(line))

    notes: list[NoteEvent] = []
    syl_i = 0
    root_pc = chords[0][0]
    base_degree = scale.index(root_pc) if root_pc in scale else 0
    center = 67 if section.energy > 0.6 else 64

    two_bar_phrases = max(section.length_bars // 2, 1)
    for phrase in range(two_bar_phrases):
        phrase_base = phrase * 2 * bpb
        # vary the motif per phrase: transpose within scale; last phrase resolves
        transpose = [0, 0, 2, 0, 3, -1][phrase % 6]
        is_last = phrase == two_bar_phrases - 1
        for i, (b, d, step) in enumerate(motif):
            beat = phrase_base + b
            if beat >= length - 0.05:
                break
            # occasional rhythmic variation (skip or split a note)
            if not is_last and rng.random() < 0.12:
                continue
            degree = base_degree + step + transpose
            pc = scale[degree % 7]
            pitch = _nearest_octave(pc, center)
            # land phrase endings on a chord tone of the current bar
            bar_i = int(beat // bpb) % len(chords)
            if i == len(motif) - 1 or is_last and i >= len(motif) - 2:
                chord_pcs = chords[bar_i]
                pitch = _nearest_octave(
                    min(chord_pcs, key=lambda c: abs(_nearest_octave(c, pitch) - pitch)),
                    pitch)
            syl = ""
            if syllables:
                syl = syllables[syl_i % len(syllables)]
                syl_i += 1
            vel = 88 + int(22 * section.energy) + (6 if b % 1 == 0 else 0)
            _note(notes, pitch, beat, d * 0.92, vel, rng, length, 0.015,
                  syllable=syl)

    return Clip(section_id=section.id, clip_type="midi",
                start_beat=section.start_bar * bpb,
                duration_beats=length, note_events=notes)
