"""EffectsProcessor: numpy track effects applied to stems while mixing.

gain, pan (constant power), eq (3 bands), compressor, de-esser, reverb (a
decaying room, by convolution), delay, doubler, chorus, distortion, robot,
telephone and autotune (pitch-synchronous, so the voice keeps its character).
And what belongs to an instrument: punch (drums), amp (guitar), rotary (organ),
tremolo (electric piano), wah (funk), echo_ends (the last word of a line) and
kick_room (bass that makes room for the bass drum).
"""
from __future__ import annotations

import logging
from functools import lru_cache

import numpy as np

from ...models.effect_params import known_params
from ...models.song import Effect, EffectChain

log = logging.getLogger(__name__)


def _fx_gain(data: np.ndarray, rate: int, params: dict) -> np.ndarray:
    return data * float(10 ** (params.get("gain_db", 0.0) / 20))


def _fx_pan(data: np.ndarray, rate: int, params: dict) -> np.ndarray:
    # constant-power pan, position -1..1
    pos = float(np.clip(params.get("position", 0.0), -1, 1))
    angle = (pos + 1) * np.pi / 4
    out = data.copy()
    out[:, 0] *= np.cos(angle) * np.sqrt(2)
    out[:, 1] *= np.sin(angle) * np.sqrt(2)
    return out


def _fx_delay(data: np.ndarray, rate: int, params: dict) -> np.ndarray:
    time_s = float(np.clip(params.get("time_seconds", 0.3), 0.01, 2.0))
    feedback = float(np.clip(params.get("feedback", 0.35), 0.0, 0.9))
    mix = float(np.clip(params.get("mix", 0.3), 0.0, 1.0))
    d = int(time_s * rate)
    wet = np.zeros_like(data)
    amp, offset = feedback, d
    while offset < len(data) and amp > 0.01:
        wet[offset:] += data[:-offset] * amp
        offset += d
        amp *= feedback
    return data + wet * mix


def _fast_len(n: int) -> int:
    """A length the FFT is quick with."""
    k = max(int(n).bit_length() - 3, 0)
    return next(m << k for m in range(4, 9) if m << k >= n)


@lru_cache(maxsize=8)
def _room(rate: int, decay: float, predelay: float) -> np.ndarray:
    """How a room answers a clap, left and right: a few early reflections and
    a dense tail in which the high tones die out first."""
    seconds = 0.35 + 3.2 * decay ** 2           # until it is 60 dB down
    n = int(seconds * 1.1 * rate)
    t = np.arange(n) / rate
    rng = np.random.default_rng(7)
    logf = np.log2(np.maximum(np.fft.rfftfreq(n, 1 / rate), 1.0))
    above = [1 / (1 + np.exp(-5 * (logf - np.log2(f))))
             for f in (180, 900, 5000)]
    bands = [(above[0] - above[1], 1.0), (above[1] - above[2], 0.85),
             (above[2] * 0.7, 0.4)]
    start = int(predelay * rate)
    out = np.zeros((n + start, 2))
    for ch in range(2):
        spec = np.fft.rfft(rng.standard_normal(n))
        tail = sum(np.fft.irfft(spec * mask, n) * 10 ** (-3 * t / (seconds * k))
                   for mask, k in bands)
        tail *= np.minimum(t / 0.012, 1)
        peak = np.abs(tail).max()
        for ms in rng.uniform(4, 45, 7):
            tail[int(ms / 1000 * rate)] += peak * rng.choice((-1, 1)) \
                * np.exp(-ms / 40)
        out[start:, ch] = tail / np.sqrt(np.sum(tail ** 2))
    return out


def _fx_reverb(data: np.ndarray, rate: int, params: dict) -> np.ndarray:
    mix = float(np.clip(params.get("mix", 0.25), 0.0, 1.0))
    decay = float(np.clip(params.get("decay", 0.5), 0.1, 0.95))
    predelay = float(np.clip(params.get("predelay_seconds", 0.015), 0, 0.2))
    if mix == 0:
        return data
    room = _room(rate, round(decay, 3), round(predelay, 4))
    size = _fast_len(len(data) + len(room))
    out = data * (1 - mix)
    for ch in range(data.shape[1]):
        wet = np.fft.irfft(np.fft.rfft(data[:, ch], size)
                           * np.fft.rfft(room[:, ch % 2], size), size)
        out[:, ch] += wet[:len(data)] * mix
    return out


def _fx_deesser(data: np.ndarray, rate: int, params: dict) -> np.ndarray:
    """Turns sharp s and t sounds down, only while they last."""
    amount = float(np.clip(params.get("amount", 0.5), 0.0, 1.0))
    n, frame = len(data), max(int(0.004 * rate), 1)
    if amount == 0 or n < frame * 8:
        return data
    logf = np.log2(np.maximum(np.fft.rfftfreq(n, 1 / rate), 1.0))
    mask = 1 / (1 + np.exp(-8 * (logf - np.log2(5200))))
    sharp = np.stack([np.fft.irfft(np.fft.rfft(data[:, ch]) * mask, n)
                      for ch in range(data.shape[1])], axis=1)
    m = n // frame

    def level(x):
        return np.sqrt(np.mean(x[:m * frame].reshape(m, -1) ** 2, axis=1)) + 1e-7
    # sharp compared to the voice itself, so it works at any volume
    voice = level(data)
    usual = np.sqrt(np.mean(voice[voice > 0.1 * voice.max()] ** 2))
    over = np.maximum(20 * np.log10(level(sharp) / usual) + 22, 0)
    cut = -np.minimum(over * amount, 14)
    cut = np.convolve(np.pad(cut, 2, "edge"), np.ones(5) / 5, "valid")
    gain = 10 ** (np.interp(np.arange(n), (np.arange(m) + 0.5) * frame, cut) / 20)
    return data + sharp * (gain[:, None] - 1)


def _tap(x: np.ndarray, delay: np.ndarray) -> np.ndarray:
    """x read back `delay` samples earlier, in between samples too."""
    at = np.arange(len(x)) - delay
    return np.interp(at, np.arange(len(x)), x, left=0.0)


def _fx_doubler(data: np.ndarray, rate: int, params: dict) -> np.ndarray:
    """The same voice twice more, a touch later and drifting in pitch, left
    and right: what singers do by recording a line again."""
    mix = float(np.clip(params.get("mix", 0.25), 0.0, 1.0))
    if mix == 0:
        return data
    mono, t = data.mean(axis=1), np.arange(len(data)) / rate
    out = data.copy()
    for ch, (ms, hz, phase) in enumerate(((17, 0.31, 0.0), (24, 0.23, 2.1))):
        delay = (ms + 3.2 * np.sin(2 * np.pi * hz * t + phase)) / 1000 * rate
        copy = _tap(mono, delay) * mix
        out[:, ch] += copy
        out[:, 1 - ch] += copy * 0.25
    return out


def _fx_distortion(data: np.ndarray, rate: int, params: dict) -> np.ndarray:
    drive = float(np.clip(params.get("drive", 3.0), 1.0, 30.0))
    mix = float(np.clip(params.get("mix", 1.0), 0.0, 1.0))
    wet = np.tanh(data * drive) / np.tanh(drive)
    return data * (1 - mix) + wet * mix


def _fx_eq(data: np.ndarray, rate: int, params: dict) -> np.ndarray:
    """FFT-based 3-band EQ: low shelf below low_freq, peak around mid_freq,
    high shelf above high_freq. Gains in dB. Zero-phase (offline render)."""
    low_gain = float(np.clip(params.get("low_gain_db", 0.0), -24, 24))
    mid_gain = float(np.clip(params.get("mid_gain_db", 0.0), -24, 24))
    high_gain = float(np.clip(params.get("high_gain_db", 0.0), -24, 24))
    if low_gain == mid_gain == high_gain == 0.0:
        return data
    low_f = float(np.clip(params.get("low_freq", 200.0), 20, 2000))
    mid_f = float(np.clip(params.get("mid_freq", 1000.0), 100, 8000))
    mid_q = float(np.clip(params.get("mid_q", 1.0), 0.2, 8.0))
    high_f = float(np.clip(params.get("high_freq", 4000.0), 500, 16000))

    n = len(data)
    freqs = np.fft.rfftfreq(n, 1 / rate)
    logf = np.log2(np.maximum(freqs, 1.0))
    # smooth shelves via sigmoid over log-frequency, peak via gaussian
    low_curve = low_gain / (1 + np.exp(4.0 * (logf - np.log2(low_f))))
    high_curve = high_gain / (1 + np.exp(-4.0 * (logf - np.log2(high_f))))
    mid_curve = mid_gain * np.exp(-0.5 * ((logf - np.log2(mid_f)) * mid_q) ** 2)
    curve = 10 ** ((low_curve + mid_curve + high_curve) / 20)

    out = np.empty_like(data)
    for ch in range(data.shape[1]):
        spec = np.fft.rfft(data[:, ch])
        out[:, ch] = np.fft.irfft(spec * curve, n=n)
    return out


def _fx_compressor(data: np.ndarray, rate: int, params: dict) -> np.ndarray:
    """Feed-forward compressor with frame-level (10 ms) envelope follower."""
    threshold_db = float(np.clip(params.get("threshold_db", -18.0), -60, 0))
    ratio = float(np.clip(params.get("ratio", 4.0), 1.0, 20.0))
    attack_s = float(np.clip(params.get("attack_seconds", 0.01), 0.001, 0.5))
    release_s = float(np.clip(params.get("release_seconds", 0.15), 0.01, 2.0))
    makeup_db = float(np.clip(params.get("makeup_db", 0.0), 0, 24))

    frame = max(int(0.01 * rate), 1)
    n_frames = int(np.ceil(len(data) / frame))
    if n_frames < 2:
        return data
    padded = np.zeros((n_frames * frame, data.shape[1]), dtype=np.float32)
    padded[:len(data)] = data
    rms = np.sqrt(np.mean(
        padded.reshape(n_frames, frame, -1).astype(np.float64) ** 2,
        axis=(1, 2))) + 1e-10
    level_db = 20 * np.log10(rms)
    over = np.maximum(level_db - threshold_db, 0.0)
    target_gain_db = -over * (1 - 1 / ratio)

    # attack/release smoothing (few thousand frames — cheap loop)
    a_coef = np.exp(-frame / (attack_s * rate))
    r_coef = np.exp(-frame / (release_s * rate))
    smoothed = np.empty_like(target_gain_db)
    g = 0.0
    for i, t in enumerate(target_gain_db):
        coef = a_coef if t < g else r_coef  # more reduction -> attack
        g = coef * g + (1 - coef) * t
        smoothed[i] = g

    gain = (10 ** ((smoothed + makeup_db) / 20)).astype(np.float32)
    per_sample = np.repeat(gain, frame)[:len(data)]
    return data * per_sample[:, None]


def _fx_robot(data: np.ndarray, rate: int, params: dict) -> np.ndarray:
    """Classic robot voice: ring modulation with a carrier + light
    quantization. carrier_hz 20-200 sets the metallic character."""
    carrier_hz = float(np.clip(params.get("carrier_hz", 55.0), 10, 400))
    mix = float(np.clip(params.get("mix", 1.0), 0.0, 1.0))
    crush = float(np.clip(params.get("crush", 0.15), 0.0, 1.0))
    t = np.arange(len(data)) / rate
    carrier = np.sin(2 * np.pi * carrier_hz * t)[:, None]
    wet = data * carrier
    if crush > 0:
        levels = 2 ** (12 - int(8 * crush))  # 12-bit .. 4-bit
        wet = np.round(wet * levels) / levels
    return (data * (1 - mix) + wet * mix).astype(np.float32)


def _fx_telephone(data: np.ndarray, rate: int, params: dict) -> np.ndarray:
    """Narrow band-pass (300-3400 Hz style) via FFT — old phone / megaphone."""
    low = float(np.clip(params.get("low_freq", 300.0), 50, 2000))
    high = float(np.clip(params.get("high_freq", 3400.0), 1000, 10000))
    drive = float(np.clip(params.get("drive", 1.5), 1.0, 10.0))
    n = len(data)
    freqs = np.fft.rfftfreq(n, 1 / rate)
    logf = np.log2(np.maximum(freqs, 1.0))
    curve = (1 / (1 + np.exp(-6.0 * (logf - np.log2(low))))
             * 1 / (1 + np.exp(6.0 * (logf - np.log2(high)))))
    out = np.empty_like(data)
    for ch in range(data.shape[1]):
        spec = np.fft.rfft(data[:, ch])
        out[:, ch] = np.fft.irfft(spec * curve, n=n)
    return (np.tanh(out * drive) / np.tanh(drive)).astype(np.float32)


def _fx_chorus(data: np.ndarray, rate: int, params: dict) -> np.ndarray:
    """Chorus: 2 modulated delay taps (5-25 ms) summed with the dry signal."""
    depth_ms = float(np.clip(params.get("depth_ms", 8.0), 1, 20))
    rate_hz = float(np.clip(params.get("rate_hz", 0.8), 0.05, 8.0))
    mix = float(np.clip(params.get("mix", 0.5), 0.0, 1.0))
    t = np.arange(len(data)) / rate
    wet = np.zeros_like(data)
    for phase in (0.0, np.pi / 2):
        mod = (0.015 + depth_ms / 1000 * (
            0.5 + 0.5 * np.sin(2 * np.pi * rate_hz * t + phase))) * rate
        for ch in range(data.shape[1]):
            wet[:, ch] += _tap(data[:, ch], mod) * 0.5
    return data * (1 - mix * 0.5) + wet * mix


_MAJOR = [0, 2, 4, 5, 7, 9, 11]
_MINOR = [0, 2, 3, 5, 7, 8, 10]


def _pitch_track(mono: np.ndarray, rate: int, hop: int) -> np.ndarray:
    """Hz per hop, 0 where nothing is sung (60-800 Hz, by autocorrelation)."""
    frame = 2 * int(rate / 60)
    size = _fast_len(2 * frame)
    padded = np.pad(mono, frame // 2)
    starts = np.arange(0, len(mono), hop)
    out = np.zeros(len(starts))
    lo, hi = int(rate / 800), int(rate / 60)
    win = np.hanning(frame)
    shape = np.fft.irfft(np.abs(np.fft.rfft(win, size)) ** 2, size)[:hi + 2]
    loud = 0.02 * max(float(np.abs(mono).max()), 1e-6)
    for a in range(0, len(starts), 512):
        seg = padded[starts[a:a + 512, None] + np.arange(frame)[None]]
        seg = (seg - seg.mean(axis=1, keepdims=True)) * win
        ac = np.fft.irfft(np.abs(np.fft.rfft(seg, size, axis=1)) ** 2, size,
                          axis=1)[:, :hi + 2] / shape
        ac /= np.maximum(ac[:, :1], 1e-12)
        best = ac[:, lo:hi].max(axis=1)
        # the first peak that is nearly the best: a later one is an octave low
        near = ac[:, lo:hi] >= 0.9 * best[:, None]
        top = near & (ac[:, lo:hi] >= ac[:, lo - 1:hi - 1]) \
            & (ac[:, lo:hi] >= ac[:, lo + 1:hi + 1])
        lag = lo + np.argmax(top, axis=1)
        rows = np.arange(len(lag))
        y0, y1, y2 = (ac[rows, lag + d] for d in (-1, 0, 1))
        bend = y0 - 2 * y1 + y2
        shift = np.where(np.abs(bend) > 1e-9, 0.5 * (y0 - y2) / np.where(
            np.abs(bend) > 1e-9, bend, 1), 0)
        ok = (best > 0.5) & top.any(axis=1) & (np.abs(seg).max(axis=1) > loud)
        out[a:a + 512] = np.where(ok, rate / (lag + np.clip(shift, -1, 1)), 0)
    return out


def _shift_pitch(data: np.ndarray, rate: int, f0: np.ndarray,
                 ratio: np.ndarray, hop: int) -> np.ndarray:
    """Move the pitch by `ratio` without moving the vowels: every vibration of
    the voice is lifted out and put back closer together or further apart."""
    n = len(data)
    mono = data.mean(axis=1)
    rest = int(0.006 * rate)                    # step where nothing is sung
    period = np.where(f0 > 0, rate / np.maximum(f0, 1), rest)
    marks: list[int] = []
    at = 0
    while at < n:
        p = period[min(at // hop, len(period) - 1)]
        if f0[min(at // hop, len(f0) - 1)] > 0 and marks:
            r = int(p * 0.2)
            a = max(at - r, marks[-1] + int(p * 0.5))
            near = mono[a:at + r + 1]
            if len(near):
                at = a + int(np.argmax(near))
        marks.append(at)
        at += max(int(p), 16)
    where = np.array(marks)
    out = np.zeros((n, data.shape[1]))
    norm = np.zeros(n)
    pos = float(marks[0])
    while pos < n:
        k = min(int(pos) // hop, len(period) - 1)
        i = int(np.searchsorted(where, pos))
        if i == len(where) or (i and pos - where[i - 1] < where[i] - pos):
            i -= 1
        half = int(period[min(where[i] // hop, len(period) - 1)])
        a, b = where[i] - half, where[i] + half
        to = int(round(pos)) - half
        skip = max(0, -a, -to)
        stop = min(2 * half, 2 * half - (b - n), n - to)
        if stop > skip:
            win = np.hanning(2 * half + 1)[skip:stop]
            out[to + skip:to + stop] += data[a + skip:a + stop] * win[:, None]
            norm[to + skip:to + stop] += win
        pos += max(half / ratio[k] if f0[k] > 0 else half, 16)
    return out / np.maximum(norm, 0.3)[:, None]


def _fx_autotune(data: np.ndarray, rate: int, params: dict) -> np.ndarray:
    """Pitch correction to the nearest note of the scale.
    params: root (0-11 pitch class), minor (0/1), strength (0-1, 1 = every
    note dead straight), speed (0-1, higher = snappier correction)."""
    root = int(params.get("root", 0)) % 12
    scale = _MINOR if params.get("minor", 0) >= 0.5 else _MAJOR
    strength = float(np.clip(params.get("strength", 1.0), 0.0, 1.0))
    speed = float(np.clip(params.get("speed", 0.8), 0.05, 1.0))
    hop = 256
    if strength == 0 or len(data) < rate // 10:
        return data
    f0 = _pitch_track(data.mean(axis=1), rate, hop)
    sung = f0 > 0
    if not sung.any():
        return data
    midi = 69 + 12 * np.log2(np.maximum(f0, 1) / 440.0)
    notes = np.array([m for m in range(24, 100) if (m - root) % 12 in scale])
    off = np.zeros(len(f0))
    glide, goal = 0.0, None
    alpha = 0.03 + 0.97 * speed ** 2
    for k in np.flatnonzero(sung):
        if not sung[k - 1]:
            goal = None
        near = notes[np.argmin(np.abs(notes - midi[k]))]
        # stay on a note until the voice is clearly closer to the next one
        if goal is None or abs(midi[k] - near) + 0.2 < abs(midi[k] - goal):
            goal = near
        glide += alpha * ((goal - midi[k]) * strength - glide)
        off[k] = glide
    return _shift_pitch(data, rate, f0, 2 ** (off / 12), hop)


def _as_loud(out: np.ndarray, data: np.ndarray) -> np.ndarray:
    """An effect changes the sound, not how loud a track is in the mix."""
    before, after = np.sqrt(np.mean(data ** 2)), np.sqrt(np.mean(out ** 2))
    return out * (before / after) if after > 1e-9 else out


def _shape(data: np.ndarray, rate: int, curve) -> np.ndarray:
    """Filter with curve(log2 of the frequency), a gain per frequency."""
    n = len(data)
    gain = curve(np.log2(np.maximum(np.fft.rfftfreq(n, 1 / rate), 1.0)))
    return np.stack([np.fft.irfft(np.fft.rfft(data[:, ch]) * gain, n)
                     for ch in range(data.shape[1])], axis=1)


def _above(logf: np.ndarray, hz: float, steep: float) -> np.ndarray:
    return 1 / (1 + np.exp(-steep * (logf - np.log2(hz))))


def _levels(data: np.ndarray, frame: int) -> np.ndarray:
    m = len(data) // frame
    return np.sqrt(np.mean(data[:m * frame].reshape(m, -1).astype(np.float64)
                           ** 2, axis=1))


def _fx_punch(data: np.ndarray, rate: int, params: dict) -> np.ndarray:
    """A squashed copy under the drums: the hits stay as they are, what is
    between them comes forward."""
    amount = float(np.clip(params.get("amount", 0.35), 0.0, 1.0))
    if amount == 0 or not np.any(data):
        return data
    usual = 20 * np.log10(np.sqrt(np.mean(data ** 2)) + 1e-9)
    squashed = _fx_compressor(data, rate, {
        "threshold_db": usual - 12, "ratio": 8, "attack_seconds": 0.004,
        "release_seconds": 0.12, "makeup_db": 10})
    return _as_loud(data + squashed * amount, data)


def _fx_amp(data: np.ndarray, rate: int, params: dict) -> np.ndarray:
    """A guitar amplifier: tubes that bend loud notes, and a loudspeaker that
    has no very low and no very high tones."""
    drive = float(np.clip(params.get("drive", 2.0), 1.0, 20.0))
    mix = float(np.clip(params.get("mix", 1.0), 0.0, 1.0))
    top = float(np.abs(data).max(initial=0.0))
    if mix == 0 or top < 1e-6:
        return data
    x = _shape(data / top, rate, lambda f: 0.35 + 0.65 * _above(f, 250, 3))
    x = np.tanh(x * drive + 0.12) - np.tanh(0.12)     # not the same up and down
    x = _shape(x, rate, lambda f: _above(f, 85, 6) * (1 - _above(f, 4800, 7))
               * (1 + 0.4 * np.exp(-0.5 * ((f - np.log2(120)) * 2.5) ** 2)
                  + 0.5 * np.exp(-0.5 * ((f - np.log2(2600)) * 2) ** 2)))
    return _as_loud(data * (1 - mix) + _as_loud(x, data) * mix, data)


def _fx_rotary(data: np.ndarray, rate: int, params: dict) -> np.ndarray:
    """The turning loudspeaker of an electric organ: the horn comes nearer and
    goes away again, on the left when it is not on the right."""
    speed = float(np.clip(params.get("rate_hz", 0.9), 0.3, 8.0))
    mix = float(np.clip(params.get("mix", 0.7), 0.0, 1.0))
    if mix == 0:
        return data
    mono, t = data.mean(axis=1, keepdims=True), np.arange(len(data)) / rate
    low = _shape(mono, rate, lambda f: 1 - _above(f, 800, 6))[:, 0]
    high = mono[:, 0] - low
    out = np.zeros((len(data), 2))
    for ch, side in enumerate((0.0, np.pi * 0.75)):
        for part, hz, depth, ms in ((high, speed, 0.35, 0.45),
                                    (low, speed * 0.83, 0.15, 0.2)):
            turn = np.sin(2 * np.pi * hz * t + side)
            out[:, ch] += _tap(part, (1 + ms * turn) / 1000 * rate) \
                * (1 - depth * (0.5 + 0.5 * np.cos(2 * np.pi * hz * t + side)))
    return _as_loud(data * (1 - mix) + _as_loud(out, data) * mix, data)


def _fx_tremolo(data: np.ndarray, rate: int, params: dict) -> np.ndarray:
    """Slowly from left to right and back, as in an old electric piano."""
    hz = float(np.clip(params.get("rate_hz", 4.5), 0.2, 12.0))
    amount = float(np.clip(params.get("amount", 0.35), 0.0, 1.0))
    wave = np.sin(2 * np.pi * hz * np.arange(len(data)) / rate)
    return data * np.stack([1 - amount * (0.5 + 0.5 * wave),
                            1 - amount * (0.5 - 0.5 * wave)], axis=1) \
        / (1 - amount / 2)


def _fx_wah(data: np.ndarray, rate: int, params: dict) -> np.ndarray:
    """A pedal that opens with every hard played note."""
    mix = float(np.clip(params.get("mix", 0.6), 0.0, 1.0))
    frame = max(int(0.005 * rate), 1)
    if mix == 0 or len(data) < frame * 8 or not np.any(data):
        return data
    level = _levels(data, frame)
    heard = level[level > 0.05 * level.max()]
    want = np.clip(level / (1.6 * np.median(heard)), 0, 1)
    open_, g = np.empty(len(want)), 0.0
    for i, w in enumerate(want):
        g += (w - g) * (0.35 if w > g else 0.04)
        open_[i] = g
    steps = 9
    at = np.interp(np.arange(len(data)), (np.arange(len(open_)) + 0.5) * frame,
                   open_) * (steps - 1)
    wet = np.zeros_like(data, dtype=np.float64)
    for k, hz in enumerate(np.geomspace(380, 2100, steps)):
        share = np.maximum(1 - np.abs(at - k), 0)
        if share.any():
            wet += share[:, None] * _shape(data, rate, lambda f: 0.12 + np.exp(
                -0.5 * ((f - np.log2(hz)) * 2.6) ** 2))
    return _as_loud(data * (1 - mix) + _as_loud(wet, data) * mix, data)


def _fx_echo_ends(data: np.ndarray, rate: int, params: dict) -> np.ndarray:
    """An echo of the last word of a line only: it fills the silence after it
    and never blurs the words."""
    mix = float(np.clip(params.get("mix", 0.25), 0.0, 1.0))
    frame = int(0.02 * rate)
    if mix == 0 or len(data) < frame * 30:
        return data
    level = _levels(data, frame)
    sings = level > 0.06 * np.percentile(level, 98) + 1e-6
    send = np.zeros(len(level))
    last, silent = -1, 0
    for i, on in enumerate([*sings, *[False] * 25]):
        if on:
            last, silent = i, 0
            continue
        silent += 1
        if silent == 25 and last >= 0:                  # half a second
            send[max(0, last - 21):last + 4] = 1
    send = np.convolve(send, np.ones(5) / 5, "same")
    gate = np.interp(np.arange(len(data)), (np.arange(len(send)) + 0.5) * frame,
                     send)[:, None]
    words = data * gate
    # softer and duller than the voice, or it sounds like a second singer
    feedback = max(float(params.get("feedback", 0.35)), 0.05)
    echo = _fx_delay(words, rate, {
        "time_seconds": params.get("time_seconds", 0.5),
        "feedback": feedback, "mix": 1.0}) - words
    echo = _shape(echo, rate, lambda f: _above(f, 250, 4)
                  * (1 - _above(f, 3800, 4)))
    return data + echo / feedback * mix


def _fx_kick_room(data: np.ndarray, rate: int, params: dict) -> np.ndarray:
    """Steps back for a moment at every bass drum, so that both are heard."""
    amount = float(np.clip(params.get("amount_db", 3.0), 0.0, 18.0))
    release = float(np.clip(params.get("release_seconds", 0.12), 0.03, 1.0))
    hits = params.get("hits") or ()
    if amount == 0 or not len(hits):
        return data
    down, up = int(0.006 * rate), int(release * rate)
    dip = np.concatenate([np.linspace(0, 1, down, endpoint=False),
                          0.5 + 0.5 * np.cos(np.linspace(0, np.pi, up))])
    depth = np.zeros(len(data))
    for s in hits:
        a = int(s * rate) - down
        skip = max(0, -a)
        part = dip[skip:max(skip, min(len(dip), len(data) - a))]
        if len(part):
            here = slice(a + skip, a + skip + len(part))
            depth[here] = np.maximum(depth[here], part)
    return data * (10 ** (-amount * depth / 20))[:, None]


_PROCESSORS = {
    "autotune": _fx_autotune,
    "gain": _fx_gain,
    "pan": _fx_pan,
    "eq": _fx_eq,
    "compressor": _fx_compressor,
    "delay": _fx_delay,
    "reverb": _fx_reverb,
    "distortion": _fx_distortion,
    "deesser": _fx_deesser,
    "doubler": _fx_doubler,
    "robot": _fx_robot,
    "telephone": _fx_telephone,
    "chorus": _fx_chorus,
    "punch": _fx_punch,
    "amp": _fx_amp,
    "rotary": _fx_rotary,
    "tremolo": _fx_tremolo,
    "wah": _fx_wah,
    "echo_ends": _fx_echo_ends,
    "kick_room": _fx_kick_room,
}


# The same in stores/playback.ts, so the studio sounds like the export.
GLUE = {"threshold_db": -20.0, "ratio": 1.8, "attack_seconds": 0.03,
        "release_seconds": 0.2}
GLUE_DRIVE = 1.35


def glue(data: np.ndarray, rate: int) -> np.ndarray:
    """What a mixing desk does to a whole band: loud moments pull everything
    together a little, and soft saturation adds warmth."""
    data = _fx_compressor(data, rate, GLUE)
    return np.tanh(data * GLUE_DRIVE) / np.float32(np.tanh(GLUE_DRIVE))


def loudness(data: np.ndarray, rate: int) -> float:
    """How loud music sounds, in dB (close to LUFS): low notes count less,
    the presence region counts more, quiet passages do not count."""
    size = 4096
    n = len(data) // size
    if n == 0:
        return -70.0
    freqs = np.maximum(np.fft.rfftfreq(size, 1 / rate), 1.0)
    weight = (freqs ** 2 / (freqs ** 2 + 38.0 ** 2)) ** 2 \
        * 10 ** (0.4 / (1 + (1500.0 / freqs) ** 4))
    blocks = np.zeros(n)
    for ch in range(data.shape[1]):
        for start in range(0, n, 512):
            part = data[start * size:min(start + 512, n) * size, ch]
            spec = np.abs(np.fft.rfft(part.reshape(-1, size), axis=1)) ** 2
            blocks[start:start + len(spec)] += \
                2 * (spec * weight).sum(axis=1) / size ** 2
    db = -0.691 + 10 * np.log10(blocks + 1e-12)
    loud = blocks[db > -70]
    if not len(loud):
        return -70.0
    gate = -0.691 + 10 * np.log10(loud.mean()) - 10
    return float(-0.691 + 10 * np.log10(blocks[db > gate].mean()))


def limit(data: np.ndarray, rate: int, ceiling: float) -> np.ndarray:
    """Look-ahead limiter: turns the volume down just before a peak and
    slowly up again after it, so nothing distorts."""
    hop = 64
    n = len(data) // hop + 2
    peaks = np.zeros(n)
    level = np.abs(data).max(axis=1)
    padded = np.zeros(n * hop, dtype=np.float32)
    padded[:len(level)] = level
    peaks = padded.reshape(n, hop).max(axis=1)
    want = np.minimum(1.0, ceiling / np.maximum(peaks, 1e-9))
    ahead = max(int(0.005 * rate / hop), 2)       # 5 ms
    wide = np.pad(want, ahead + 1, constant_values=1.0)
    low = np.lib.stride_tricks.sliding_window_view(
        wide, 2 * ahead + 3).min(axis=1)
    back = 1 - float(np.exp(-hop / (0.12 * rate)))
    gain = np.empty(n)
    g = 1.0
    for i, w in enumerate(low):
        g = w if w < g else g + (w - g) * back
        gain[i] = g
    smooth = np.convolve(np.pad(gain, ahead // 2 + 1, mode="edge"),
                         np.ones(ahead) / ahead, mode="same")
    smooth = smooth[ahead // 2 + 1:ahead // 2 + 1 + n]
    per_sample = np.interp(np.arange(len(data)), np.arange(n) * hop, smooth)
    return np.clip(data * per_sample[:, None].astype(np.float32),
                   -ceiling, ceiling)


def apply_effect_chain(data: np.ndarray, rate: int,
                       chain: EffectChain, kicks: tuple[float, ...] = ()
                       ) -> tuple[np.ndarray, list[str]]:
    """Apply enabled effects in order; `kicks` are the seconds at which the
    bass drum of the song plays. Returns (audio, warnings)."""
    warnings: list[str] = []
    for effect in chain.effects:
        if not effect.enabled:
            continue
        proc = _PROCESSORS.get(effect.effect_type)
        if proc is None:
            warnings.append(f"unknown effect {effect.effect_type!r} skipped")
            continue
        try:
            params, _ = known_params(effect.effect_type, effect.params)
            if effect.effect_type == "kick_room":
                params["hits"] = kicks
            data = proc(data, rate, params).astype(np.float32)
        except Exception as e:
            warnings.append(f"effect {effect.effect_type!r} failed: {e}")
    return data, warnings
