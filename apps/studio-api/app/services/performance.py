"""The written notes as a player would play them.

A score says which note, when and how loud. What makes it music is in between:
a player drifts a little instead of being randomly off, joins notes, holds the
pedal, swells and lets a long note come alive. This adds that while the sound
is made. The notes in the song itself stay exactly as written.
"""
from __future__ import annotations

import hashlib
from dataclasses import dataclass, field
from functools import lru_cache

import numpy as np

from ..models.song import SongProject, Track
from . import timing

# (drift of the whole band, of one player: both in ms; of the touch: velocity)
FEELS = {"tight": (1.5, 1.5, 3.0), "natural": (6.0, 5.0, 5.0),
         "loose": (10.0, 9.0, 7.0)}
# raise when it sounds different, so that kept stems are made again
VERSION = 1

_JOINED = {"bass", "guitar", "synth", "strings", "brass"}
_SWELLS = {"synth", "strings", "brass"}
# General MIDI keyboards without a pedal: harpsichord, clavinet, the organs
_NO_PEDAL = {6, 7, *range(16, 24)}


@dataclass
class Note:
    start: float            # beats
    dur: float
    midi: int
    velocity: int


@dataclass
class Performance:
    notes: list[Note] = field(default_factory=list)
    # (beat, controller, value): 1 vibrato, 11 expression, 64 pedal
    controls: list[tuple[float, int, int]] = field(default_factory=list)


@lru_cache(maxsize=64)
def _drift(n: int, seed: str) -> np.ndarray:
    """People do not play like dice: a bit late now means a bit late in a
    moment too (1/f noise, which listeners prefer over random deviations)."""
    rng = np.random.default_rng(
        int(hashlib.sha256(seed.encode()).hexdigest()[:12], 16))
    freq = np.fft.rfftfreq(n)
    freq[0] = 1.0
    spec = (rng.standard_normal(len(freq))
            + 1j * rng.standard_normal(len(freq))) / np.sqrt(freq)
    spec[0] = 0
    x = np.fft.irfft(spec, n)
    return np.clip(x / max(float(x.std()), 1e-9), -2.2, 2.2)


def perform(project: SongProject, track: Track, take: int = 0) -> Performance:
    """`take` 1 is the same player recording the part a second time."""
    notes = sorted((Note(c.start_beat + n.start_beat, n.duration_beats,
                         n.midi_note, n.velocity)
                    for c in track.clips if c.clip_type == "midi"
                    for n in c.note_events), key=lambda n: (n.start, n.midi))
    feel = FEELS.get(project.mix_settings.feel)
    if feel is None or not notes:
        return Performance(notes)
    together, alone, touch = feel
    drums = track.instrument_config.is_drum_kit or track.track_type == "drums"
    if any(c.clip_type == "sample" and c.loop
           for t in project.tracks for c in t.clips):
        together = min(together, 2.0)         # a loop does not drift along
    if drums:
        alone *= 0.5
    ms = 1 / max(timing.beats_to_seconds(project, 1.0) * 1000, 1e-6)  # beats
    size = int(max(n.start + n.dur for n in notes) * 4) + 65
    who = f"{project.id}:{track.id}:{take}"
    late = (_drift(size, project.id) * together
            + _drift(size, who) * alone * (1.4 if take else 1.0)) * ms
    loud = _drift(size, who + ":touch") * touch

    out = Performance()
    if not drums:
        if track.track_type in _JOINED:
            _join(notes)
        if track.track_type == "keys" and _has_pedal(track):
            _pedal(notes, out)
        if track.track_type in _SWELLS:
            _swell(notes, out)
    for n in notes:
        at = min(int(n.start * 4), size - 1)
        out.notes.append(Note(max(0.0, n.start + late[at]), n.dur, n.midi,
                              int(np.clip(round(n.velocity + loud[at]), 12, 127))))
    if not drums:
        _keep_apart(out.notes, 8 * ms)
    return out


def _groups(notes: list[Note]) -> list[list[Note]]:
    """Notes that start together: a chord, or a strum."""
    out: list[list[Note]] = []
    for n in notes:
        if out and n.start - out[-1][0].start < 0.12:
            out[-1].append(n)
        else:
            out.append([n])
    return out


def _join(notes: list[Note]) -> None:
    """Hold a note until the next one; short notes are short on purpose."""
    groups = _groups(notes)
    for now, after in zip(groups, groups[1:]):
        for n in now:
            gap = after[0].start - (n.start + n.dur)
            if n.dur >= 0.4 and 0 < gap < 0.35:
                n.dur = after[0].start - n.start + 0.02


def _keep_apart(notes: list[Note], gap: float) -> None:
    """The same key can only be pressed again after it was let go."""
    last: dict[int, Note] = {}
    for n in sorted(notes, key=lambda n: n.start):
        before = last.get(n.midi)
        if before is not None:
            before.dur = max(min(before.dur, n.start - before.start - gap),
                             1 / 64)
        last[n.midi] = n


def _has_pedal(track: Track) -> bool:
    c = track.instrument_config
    return "organ" not in c.synth_patch if c.synth_patch \
        else c.program not in _NO_PEDAL


def _pedal(notes: list[Note], out: Performance) -> None:
    """Down with the harmony, up as it changes. Only where chords ring
    already: stabs stay short, and a run of many tones would become mud."""
    windows: dict[int, list[Note]] = {}
    for n in notes:
        windows.setdefault(int(n.start // 2), []).append(n)
    held: set[int] = set()
    down = False
    for w in range(min(windows), max(windows) + 2):
        here = windows.get(w, [])
        tones = {n.midi % 12 for n in here}
        starts = sorted({round(n.start, 1) for n in here})
        step = min((b - a for a, b in zip(starts, starts[1:])), default=2.0)
        rings = here and float(np.median([n.dur for n in here])) \
            >= min(0.7, max(step * 1.2, 0.3))
        if not here:
            if down and w * 2 - max(n.start + n.dur for n in notes
                                    if n.start < w * 2) > 0:
                out.controls.append((w * 2 + 0.5, 64, 0))
                down, held = False, set()
            continue
        if not rings or len(tones) > 5:
            if down:
                out.controls.append((here[0].start + 0.02, 64, 0))
            down, held = False, set()
            continue
        if not down or not tones <= held:
            at = here[0].start
            if down:
                out.controls.append((at + 0.03, 64, 0))
            out.controls.append((at + 0.12, 64, 127))
            held = set()
        down, held = True, held | tones
    if down:
        out.controls.append((max(n.start + n.dur for n in notes), 64, 0))


def _swell(notes: list[Note], out: Performance) -> None:
    """Long notes grow and settle; the vibrato comes in late."""
    out.controls.append((0.0, 11, 108))
    for g in _groups(notes):
        start, dur = g[0].start, max(n.dur for n in g)
        if dur < 1.5:
            continue
        steps = min(int(dur * 4), 24)
        for i in range(steps + 1):
            f = i / steps
            out.controls.append((start + f * dur * 0.98, 11, int(
                92 + 32 * np.sin(np.pi * min(f * 1.15, 1.0) ** 0.8))))
            if len(g) <= 2:
                out.controls.append((start + f * dur * 0.98, 1, int(
                    55 * min(max(f - 0.3, 0.0) / 0.4, 1.0))))
        out.controls.append((start + dur, 11, 108))
        if len(g) <= 2:
            out.controls.append((start + dur, 1, 0))


def with_pedal(p: Performance) -> list[Note]:
    """For an instrument that knows no pedal: hold the notes themselves."""
    pedal = sorted((b, v) for b, c, v in p.controls if c == 64)
    if not pedal:
        return p.notes
    spans, since = [], None
    for beat, value in pedal:
        if value and since is None:
            since = beat
        elif not value and since is not None:
            spans.append((since, beat))
            since = None
    out = []
    for n in p.notes:
        end = n.start + n.dur
        up = next((b for a, b in spans if a <= end <= b), end)
        out.append(Note(n.start, up - n.start, n.midi, n.velocity))
    _keep_apart(out, 0.01)
    return out
