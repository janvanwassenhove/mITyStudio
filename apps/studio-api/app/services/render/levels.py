"""Every instrument as loud as the others, before anyone touches a fader.

One bank plays its piano ten times as loud as another its strings. Without
this a fader at 100% means something else for every sound, and a melody can
disappear while its volume says it should not.
"""
from __future__ import annotations

import numpy as np

from .effects import limit, loudness

VERSION = 1
# in dB, close to LUFS, of the parts where the instrument plays
_LEVEL = {"drums": -16.5, "bass": -18.0, "fx": -22.0}
_OTHERS = -17.5
_MOST = 24.0


def even_out(data: np.ndarray, rate: int, track_type: str) -> np.ndarray:
    now = loudness(data, rate)
    if now <= -65:
        return data
    gain = np.clip(_LEVEL.get(track_type, _OTHERS) - now, -_MOST, _MOST)
    data = (data * 10 ** (gain / 20)).astype(np.float32)
    return limit(data, rate, 0.98) if np.abs(data).max() > 0.98 else data


def left_and_right(one: np.ndarray, two: np.ndarray) -> np.ndarray:
    """Two takes of a part, each on its own side but not at the very edge:
    on one speaker both must still be there."""
    n = max(len(one), len(two))
    out = np.zeros((n, 2), np.float32)
    for data, near in ((one, 0), (two, 1)):
        mono = data.mean(axis=1)
        out[:len(mono), near] += 0.92 * mono
        out[:len(mono), 1 - near] += 0.35 * mono
    return out
