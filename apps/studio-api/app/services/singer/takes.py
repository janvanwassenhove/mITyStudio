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
COMFORTABLE = 2.2    # syllables per second the model sings without skipping
MAX_SLOW = 2.2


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


def unheard_lines(lines: list[str], heard: str) -> list[str]:
    """The lyric lines of which half the words or more did not come through."""
    wanted = [(i, w) for i, ln in enumerate(lines) for w in words(ln)]
    b = words(heard)
    # best alignment: how many wanted words are found, in order
    best = [[0.0] * (len(b) + 1) for _ in range(len(wanted) + 1)]
    for i, (_, x) in enumerate(wanted, 1):
        for j, y in enumerate(b, 1):
            best[i][j] = max(best[i - 1][j], best[i][j - 1],
                             best[i - 1][j - 1] + _alike(x, y))
    i, j, found = len(wanted), len(b), [0] * len(lines)
    while i and j:
        if best[i][j] == best[i - 1][j]:
            i -= 1
        elif best[i][j] == best[i][j - 1]:
            j -= 1
        else:
            i, j = i - 1, j - 1
            found[wanted[i][0]] += 1
    return [ln for ln, n in zip(lines, found)
            if words(ln) and n <= len(words(ln)) / 2]


def _alike(a: str, b: str) -> float:
    unlike = _unlike(a, b)
    return 1.0 - unlike if unlike <= 0.6 else 0.0


def slowness(notes: list[dict]) -> float:
    """How many times slower a phrase must be sung for every word to come
    through; 1 = as written. Above about three syllables per second the model
    stays behind and then skips a whole line to catch up."""
    n = min(8, len(notes))
    if n < 4:
        return 1.0
    fastest = max(n / max(notes[i + n - 1]["end"] - notes[i]["start"], 0.1)
                  for i in range(len(notes) - n + 1))
    slow = round(min(fastest / COMFORTABLE, MAX_SLOW), 1)
    return slow if slow >= 1.2 else 1.0


def faster(w: np.ndarray, sr: int, speed: float, lead: float) -> np.ndarray:
    """Bring a phrase that was sung slowly back to its tempo, at the same
    pitch. The first note stays `lead` seconds from the start."""
    if speed <= 1 or not len(w):
        return w
    before = lead * sr
    return _pieces(w, sr, lambda at: before + (at - before) * speed,
                   int(before + (len(w) - before) / speed))


def _pieces(w: np.ndarray, sr: int, source, length: int) -> np.ndarray:
    """A recording with another timing: at sample `at` sounds what was at
    `source(at)`. Pieces are overlapped where they fit best, so nothing is
    synthesised."""
    hop = int(0.012 * sr)
    size, reach = 2 * hop, int(0.009 * sr)
    window = np.hanning(size + 1)[:-1].astype(np.float32)
    edge = size + reach
    x = np.concatenate([np.zeros(edge), w, np.zeros(2 * edge)]
                       ).astype(np.float32)
    count = length // hop + 2
    out = np.zeros((count + 1) * hop, np.float32)
    # piece k is centred on sample k * hop
    wants = np.clip(source(np.arange(count) * float(hop)) - hop + edge,
                    0, len(x) - size).astype(int)
    at = int(wants[0])
    for k, want in enumerate(wants):
        if k:
            follow = x[at + hop:at + hop + size]
            low = max(0, want - reach)
            near = x[low:want + reach + size]
            if len(follow) == size and len(near) > size:
                power = np.convolve(near ** 2, np.ones(size, np.float32),
                                    "valid")
                at = low + int(np.argmax(
                    np.correlate(near, follow, "valid")
                    / (np.sqrt(np.maximum(power, 0)) + 1e-3)))
            else:
                at = want
        out[k * hop:k * hop + size] += x[at:at + size] * window
    return out[hop:hop + length]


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
            amount: float, vibrato: float = 1.0) -> np.ndarray:
    """Draw a sung pitch curve towards the written notes. Up to one half only
    drifting is corrected and vibrato stays; at 1 every note is dead straight,
    the well-known effect. `vibrato` is how much of the quick movement stays
    besides that. Unvoiced frames (0) stay unvoiced."""
    amount = float(np.clip(amount, 0, 1))
    voiced = f0 > 0
    if (amount == 0 and vibrato == 1) or not voiced.any() or not notes:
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
    keep_slow, keep_fast = 1 - amount, vibrato * (1 - max(0.0, 2 * amount - 1))
    out = f0.astype(float).copy()
    new = target + slow * keep_slow + fast * keep_fast
    out[near] = 440.0 * 2 ** ((new[near] - 69) / 12)
    return out


def octave_off(f0: np.ndarray, hop: float, notes: list[dict]) -> int:
    """Semitones (0 or whole octaves) that bring a take back to the octave it
    was written in: the model now and then sings all of it an octave lower."""
    off = []
    for n in notes:
        sung = f0[int(n["onset"] / hop):int(n["offset"] / hop)]
        sung = sung[sung > 0]
        off.extend(n["pitch"] - 69 - 12 * np.log2(sung / 440.0))
    return 12 * int(round(float(np.median(off)) / 12)) if off else 0


def bend(w: np.ndarray, sr: int, f0: np.ndarray, wanted: np.ndarray,
         hop: float) -> np.ndarray:
    """The take itself with another pitch curve, for changes of less than a
    semitone or two: it is played a little faster or slower from moment to
    moment. What that shifts in time is put back in small steps."""
    ratio = np.ones(len(f0))
    m = (f0 > 0) & (wanted > 0)
    ratio[m] = np.clip(wanted[m] / f0[m], 0.89, 1.12)
    t = np.arange(len(w)) / sr
    speed = np.interp(t, (np.arange(len(f0)) + 0.5) * hop, ratio)
    place = np.concatenate([[0.0], np.cumsum(speed)[:-1]])     # in samples
    out = np.interp(place, np.arange(len(w)), w).astype(np.float32)
    if np.abs(place - np.arange(len(w))).max() < 0.012 * sr:
        return out
    return _pieces(out, sr, lambda at: np.interp(at, place,
                                                 np.arange(len(w))), len(w))


def colour(sung: np.ndarray, voice: np.ndarray, sr: int,
           slow: float = 1.0) -> np.ndarray:
    """The take itself, coloured like the voice. The voice step makes a new
    recording that sounds like the person but mumbles; both run in step, at
    the same pitch. So only its spectrum in broad strokes is taken over, and
    the words and the force of the take stay."""
    n = min(len(sung), len(voice))
    size, hop = 1024, 256
    window = np.hanning(size + 1)[:-1].astype(np.float32)
    pad = np.zeros(size, np.float32)
    a, b = (np.lib.stride_tricks.sliding_window_view(
        np.concatenate([pad, x[:n], pad, pad]), size)[::hop] * window
        for x in (sung, voice))
    a, b = np.fft.rfft(a), np.fft.rfft(b)

    def broad(x: np.ndarray) -> np.ndarray:
        x = np.abs(x) ** 2
        for width, axis in ((200 / (sr / size), 1),
                            (0.04 * slow * sr / hop, 0)):
            r = np.arange(-int(3 * width) - 1, int(3 * width) + 2)
            bell = np.exp(-0.5 * (r / width) ** 2)
            x = np.apply_along_axis(_smooth, axis, x, bell / bell.sum())
        return x
    ea, eb = broad(a), broad(b)
    floor = float(ea.max()) * 1e-7 + 1e-12
    gain = np.clip(np.sqrt((eb + floor) / (ea + floor)), 0.125, 8.0)
    parts = np.fft.irfft(a * gain, size) * window
    out = np.zeros(len(parts) * hop + size)
    for k, x in enumerate(parts):
        out[k * hop:k * hop + size] += x
    return (out[size:size + n] / 1.5).astype(np.float32)


def _smooth(x: np.ndarray, box: np.ndarray) -> np.ndarray:
    full = np.convolve(x, box, "full")
    a = (len(box) - 1) // 2
    return full[a:a + len(x)]


def octave_shift(notes: list[dict], gender: str, spoken: bool = False,
                 loud: bool = False) -> int:
    """Semitones (whole octaves) that put a melody where this voice sings, or
    rap where it talks. A voice only gets loud and rough high in its range:
    at ease a man sings an octave lower, close to talking."""
    male = gender == "male"
    centre = (55 if male else 65) - (7 if spoken else 0) \
        + ((7 if male else 2) if loud else 0)
    middle = float(np.median([n["pitch"] for n in notes]))
    return min((-36, -24, -12, 0, 12, 24, 36),
               key=lambda s: (abs(middle + s - centre), abs(s)))


def follows(chroma_a: np.ndarray, beat_a: np.ndarray,
            chroma_b: np.ndarray, beat_b: np.ndarray) -> dict:
    """How well a played band (b) follows its written parts (a). Chroma is
    12 x frames, beat the strength of the attacks per frame (23 ms)."""
    second = 43

    def bars(c: np.ndarray, n: int) -> np.ndarray:
        x = np.stack([c[:, i:i + second].mean(1)
                      for i in range(0, max(n - second, 0) + 1, second)])
        x = x - x.mean(1, keepdims=True)
        return x / np.maximum(np.linalg.norm(x, axis=1, keepdims=True), 1e-6)
    n = min(chroma_a.shape[1], chroma_b.shape[1])
    a = bars(chroma_a, n)
    match = [float((a * bars(np.roll(chroma_b, k, 0), n)).sum(1).mean())
             for k in range(12)]
    n = min(len(beat_a), len(beat_b))

    def flat(x: np.ndarray) -> np.ndarray:
        x = x[:n] - x[:n].mean()
        return x / max(float(np.linalg.norm(x)), 1e-6)
    x, y = flat(beat_a), flat(beat_b)
    lags = range(-12, 13)
    beat = [float(np.dot(x, np.roll(y, k))) for k in lags]
    best = int(np.argmax(beat))
    late = -list(lags)[best] * 512 / 22050 * 1000
    chords, other = match[0], max(match[1:])
    return {"chords": round(chords, 2), "beat": round(beat[best], 2),
            "late_ms": round(late),
            "score": round(chords + beat[best]
                           - (0.5 if abs(late) > 60 else 0), 3),
            "good": bool(chords > 0.3 and chords > other
                         and beat[best] > 0.4 and abs(late) <= 60)}
