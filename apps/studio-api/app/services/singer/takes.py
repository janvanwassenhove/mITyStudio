"""Judging sung takes: words, pitch and drop-outs in one number.

Every attempt of the singing model comes out different: one take swallows a
word, another sings an octave off. The worker sings several and keeps the best
one. Kept free of torch so the backend and the tests can import it.
"""
from __future__ import annotations

import re
from difflib import SequenceMatcher
from pathlib import Path

import numpy as np

HOP = 0.01   # seconds per frame of the f0 / loudness curves


def words(text: str) -> list[str]:
    return re.sub(r"[^\w\s']", " ", text.lower()).split()


def _unlike(a: str, b: str) -> float:
    """0 = the same word, 1 = nothing alike. A listener writing "leek" for
    "leeg" heard the right sound."""
    return 0.0 if a == b else 1.0 - SequenceMatcher(None, a, b).ratio()


def compare_words(wanted: str, heard: str) -> tuple[float, int, int]:
    """(word error rate, 0 = every word understood; words not sung at all;
    words that do not belong there, which is what a stutter sounds like)."""
    a, b = words(wanted), words(heard)
    if not a:
        return 0.0, 0, 0
    # per cell: cost, wanted words skipped and words added to get there
    row = [(float(j), 0, j) for j in range(len(b) + 1)]
    for i, x in enumerate(a, 1):
        new = [(float(i), i, 0)]
        for j, y in enumerate(b, 1):
            unlike = _unlike(x, y)
            c, gone, added = row[j - 1]
            swap = (c + unlike, gone + (unlike > 0.6), added)
            c, gone, added = row[j]
            skip = (c + 1, gone + 1, added)
            c, gone, added = new[j - 1]
            new.append(min(skip, (c + 1, gone, added + 1), swap))
        row = new
    # "van nacht" for "vannacht" is the same sound, not an extra word
    if "".join(a) == "".join(b):
        return 0.0, 0, 0
    return row[-1][0] / len(a), row[-1][1], row[-1][2]


def pitch_error_cents(f0: np.ndarray, notes: list[dict]) -> float:
    """Median distance to the written notes; about 1200 = an octave off."""
    errors: list[float] = []
    for n in notes:
        a = int((n["onset"] + 0.06) / HOP)
        b = int((n["offset"] - 0.04) / HOP)
        sung = f0[a:b]
        sung = sung[sung > 0]
        target = 440.0 * 2 ** ((n["pitch"] - 69) / 12)
        errors.extend(np.abs(1200 * np.log2(sung / target)))
    return float(np.median(errors)) if errors else 2400.0


def silent_share(level_db: np.ndarray, notes: list[dict]) -> float:
    """Part of the written notes where no voice is heard."""
    quiet = total = 0
    for n in notes:
        part = level_db[int(n["onset"] / HOP):int(n["offset"] / HOP)]
        total += len(part)
        quiet += int((part < -25.0).sum())
    return quiet / total if total else 1.0


def penalty(wer: float, cents: float, silent: float,
            wrong_words: int = 0) -> float:
    """Lower is better. Words weigh most, a wrong octave is disqualifying."""
    return (100 * min(wer, 1.5) + 0.4 * max(cents - 25, 0) + 60 * silent
            + 5 * wrong_words + (100 if cents > 300 else 0))


def good_enough(wer: float, cents: float, silent: float,
                dropped: int, extra: int = 0) -> bool:
    """Otherwise the phrase is sung again. A missing word and a stutter are
    what listeners notice first, so neither may be there."""
    return (dropped == 0 and extra == 0 and wer <= 0.2 and cents < 60
            and silent < 0.25)


def usable(verdict: dict) -> bool:
    """Good enough to offer as another version."""
    return (verdict["cents"] < 100 and verdict["wer"] <= 0.35
            and verdict["silent"] < 0.35)


def version_path(path: Path, k: int) -> Path:
    """Where the k-th best take of a phrase is kept; 0 is the best."""
    return path if k == 0 else path.with_name(f"{path.stem}_v{k}{path.suffix}")


def tune_f0(f0: np.ndarray, hop: float, notes: list[dict],
            amount: float) -> np.ndarray:
    """Draw a sung pitch curve towards the written notes. Up to one half only
    drifting is corrected and vibrato stays; at 1 every note is dead straight,
    the well-known effect. Unvoiced frames (0) stay unvoiced."""
    amount = float(np.clip(amount, 0, 1))
    voiced = f0 > 0
    if amount == 0 or not voiced.any() or not notes:
        return f0
    t = np.arange(len(f0)) * hop
    # a note counts until the next one begins
    onsets = np.array([n["onset"] for n in notes]) - 0.03
    which = np.clip(np.searchsorted(onsets, t, "right") - 1, 0, len(notes) - 1)
    target = np.array([n["pitch"] for n in notes], dtype=float)[which]
    off = np.zeros(len(f0))
    off[voiced] = 69 + 12 * np.log2(f0[voiced] / 440.0) - target[voiced]
    # far from the note it is something else (a slide, a wrong octave)
    near = voiced & (np.abs(off) < 3)
    width = max(1, int(round(0.2 / hop)))
    box = np.ones(width)
    # the slow part of the deviation, per note so that steps stay steps
    slow = np.zeros(len(f0))
    for k in np.unique(which[near]):
        m = near & (which == k)
        lo, hi = np.flatnonzero(m)[[0, -1]]
        part, weight = off[lo:hi + 1] * m[lo:hi + 1], m[lo:hi + 1].astype(float)
        slow[lo:hi + 1] = _smooth(part, box) / np.maximum(_smooth(weight, box),
                                                          1e-9)
    fast = off - slow
    keep_slow, keep_fast = 1 - amount, 1 - max(0.0, 2 * amount - 1)
    out = f0.astype(float).copy()
    new = target + slow * keep_slow + fast * keep_fast
    out[near] = 440.0 * 2 ** ((new[near] - 69) / 12)
    return out


def _smooth(x: np.ndarray, box: np.ndarray) -> np.ndarray:
    full = np.convolve(x, box, "full")
    a = (len(box) - 1) // 2
    return full[a:a + len(x)]


def octave_shift(notes: list[dict], gender: str) -> int:
    """Semitones (whole octaves) that put a melody where this voice sings."""
    centre = 55 if gender == "male" else 65
    middle = float(np.median([n["pitch"] for n in notes]))
    return min((-36, -24, -12, 0, 12, 24, 36),
               key=lambda s: (abs(middle + s - centre), abs(s)))
