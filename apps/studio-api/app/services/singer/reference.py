"""The few seconds of a voice the singing model listens to.

People record whatever they have: a guided wizard session, a whole song, a
voice memo with a long silence in front. The model hears only 12 seconds, so
those should be the 12 with the most clear, steady voice in them.
"""
from __future__ import annotations

import hashlib
from pathlib import Path

import numpy as np

from ...config import get_config
from ..audio_io import read_audio, resample_linear, write_wav

SECONDS = 12.0
RATE = 24000
HOP = 240            # 10 ms
_MAX_SCAN = 300.0    # seconds of one recording to look through


def _activity(mono: np.ndarray) -> np.ndarray:
    """1 where someone is clearly talking or singing, per 10 ms."""
    n = len(mono) // HOP
    if n == 0:
        return np.zeros(0)
    rms = np.sqrt(np.mean(mono[:n * HOP].reshape(n, HOP) ** 2, axis=1))
    db = 20 * np.log10(rms + 1e-7)
    loud, floor = np.percentile(db, 95), np.percentile(db, 5)
    # at least 25 dB below the voice, or halfway to the room noise
    return (db > max(loud - 25.0, (loud + floor) / 2)).astype(float)


def best_window(mono: np.ndarray, seconds: float = SECONDS) -> tuple[int, float]:
    """(start sample, share of that window with voice)."""
    act = _activity(mono)
    width = int(seconds * RATE / HOP)
    if len(act) <= width:
        # shorter recordings count for the voice they do hold
        return 0, float(act.sum() / width) if width else 0.0
    total = np.concatenate([[0.0], np.cumsum(act)])
    share = (total[width:] - total[:-width]) / width
    start = int(np.argmax(share))
    return start * HOP, float(share[start])


def _mono(path: Path) -> np.ndarray:
    data, rate = read_audio(path)
    mono = data[:int(_MAX_SCAN * rate)].mean(axis=1)
    if rate != RATE:
        mono = resample_linear(mono[:, None], rate, RATE)[:, 0]
    return mono.astype(np.float32)


def recordings_of(profile) -> list[Path]:
    from .. import asset_repo
    out = []
    for rid in profile.source_recording_ids:
        asset = asset_repo.get_asset(rid)
        if asset is not None and not asset.is_missing \
                and Path(asset.original_path).exists():
            out.append(Path(asset.original_path))
    return out


def build_reference(paths: list[Path]) -> Path:
    """One 12-second wav from the best part of these recordings (cached)."""
    if not paths:
        raise RuntimeError("this voice has no usable recording")
    stamp = ";".join(f"{p}:{p.stat().st_mtime_ns}" for p in paths)
    key = hashlib.sha256(f"1:{stamp}".encode()).hexdigest()[:24]
    out = get_config().analysis_cache_dir / "singer" / f"voice_{key}.wav"
    if out.exists():
        return out
    pieces: list[tuple[float, np.ndarray]] = []
    for p in paths:
        try:
            mono = _mono(p)
        except Exception:  # noqa: BLE001 — one broken file is not fatal
            continue
        start, share = best_window(mono)
        # plain reading shows a voice best; range exercises show its edges
        bonus = 0.15 if "reading" in p.name or "speech" in p.name else 0.0
        pieces.append((share + bonus, mono[start:start + int(SECONDS * RATE)]))
    if not pieces:
        raise RuntimeError("this voice has no readable recording")
    pieces.sort(key=lambda x: -x[0])
    joined, need = [], int(SECONDS * RATE)
    for _, piece in pieces:       # short recordings are put one after another
        peak = float(np.abs(piece).max(initial=0.0))
        if peak > 1e-3:
            joined.append(piece / peak * 0.85)
            need -= len(piece)
        if need <= 0:
            break
    if not joined:
        raise RuntimeError("this voice's recordings are silent")
    ref = np.concatenate(joined)[:int(SECONDS * RATE)]
    out.parent.mkdir(parents=True, exist_ok=True)
    write_wav(out, ref[:, None], RATE)
    return out
