"""Judging sung takes: words, pitch and drop-outs in one number.

Every attempt of the singing model comes out different: one take swallows a
word, another sings an octave off. The worker sings several and keeps the best
one. Kept free of torch so the backend and the tests can import it.
"""
from __future__ import annotations

import re
from difflib import SequenceMatcher

import numpy as np

HOP = 0.01   # seconds per frame of the f0 / loudness curves


def words(text: str) -> list[str]:
    return re.sub(r"[^\w\s']", " ", text.lower()).split()


def _unlike(a: str, b: str) -> float:
    """0 = the same word, 1 = nothing alike. A listener writing "leek" for
    "leeg" heard the right sound."""
    return 0.0 if a == b else 1.0 - SequenceMatcher(None, a, b).ratio()


def compare_words(wanted: str, heard: str) -> tuple[float, int]:
    """(word error rate, 0 = every word understood; words not sung at all)."""
    a, b = words(wanted), words(heard)
    if not a:
        return 0.0, 0
    # per cell: cost, and how many wanted words were skipped to get there
    row = [(float(j), 0) for j in range(len(b) + 1)]
    for i, x in enumerate(a, 1):
        new = [(float(i), i)]
        for j, y in enumerate(b, 1):
            unlike = _unlike(x, y)
            swap = (row[j - 1][0] + unlike, row[j - 1][1] + (unlike > 0.6))
            new.append(min((row[j][0] + 1, row[j][1] + 1),
                           (new[j - 1][0] + 1, new[j - 1][1]), swap))
        row = new
    return row[-1][0] / len(a), row[-1][1]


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


def penalty(wer: float, cents: float, silent: float) -> float:
    """Lower is better. Words weigh most, a wrong octave is disqualifying."""
    return (100 * min(wer, 1.5) + 0.4 * max(cents - 25, 0) + 60 * silent
            + (100 if cents > 300 else 0))


def good_enough(wer: float, cents: float, silent: float,
                dropped: int) -> bool:
    """Otherwise the phrase is sung again. A missing word is what listeners
    notice first, so none may be missing."""
    return dropped == 0 and wer <= 0.2 and cents < 60 and silent < 0.25


def octave_shift(notes: list[dict], gender: str) -> int:
    """Semitones (whole octaves) that put a melody where this voice sings."""
    centre = 55 if gender == "male" else 65
    middle = float(np.median([n["pitch"] for n in notes]))
    return min((-36, -24, -12, 0, 12, 24, 36),
               key=lambda s: (abs(middle + s - centre), abs(s)))
