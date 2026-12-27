"""Sample analysis: lightweight, dependable metrics (numpy) plus filename
heuristics for BPM/key. Unreliable estimates are stored as null + warning.
Analysis results live in SQLite, never next to the original files.
"""
from __future__ import annotations

import json
import logging
import os
import threading
from pathlib import Path

import numpy as np

from ..db import get_db
from ..models.asset import Asset
from . import asset_repo, sample_names
from .audio_io import AudioReadError, read_audio

log = logging.getLogger(__name__)

ANALYSIS_VERSION = 3   # 3: CLAP content tags + retrieval embedding

_F0_FRAME = 2048
_F0_HOP = 512


def frame_f0(audio: np.ndarray, rate: int,
             lo_hz: float = 60, hi_hz: float = 600) -> np.ndarray:
    """Per-frame fundamental frequency via autocorrelation (0 = unvoiced)."""
    mono = audio if audio.ndim == 1 else audio.mean(axis=1)
    n_frames = max((len(mono) - _F0_FRAME) // _F0_HOP + 1, 0)
    f0 = np.zeros(n_frames)
    lo, hi = int(rate / hi_hz), int(rate / lo_hz)
    for k in range(n_frames):
        seg = mono[k * _F0_HOP:k * _F0_HOP + _F0_FRAME]
        if np.abs(seg).max() < 0.02:
            continue
        seg = seg - seg.mean()
        ac = np.correlate(seg, seg, mode="full")[_F0_FRAME - 1:]
        if hi >= len(ac):
            continue
        lag = lo + int(np.argmax(ac[lo:hi]))
        if ac[lag] > 0.30 * ac[0]:
            f0[k] = rate / lag
    return f0


def _estimate_bpm_autocorr(mono: np.ndarray, rate: int) -> float | None:
    """Coarse onset-envelope autocorrelation BPM estimate; None if unsure."""
    if mono.size < rate:  # under a second: no tempo
        return None
    hop = 512
    frames = len(mono) // hop
    if frames < 64:
        return None
    env = np.abs(mono[:frames * hop]).reshape(frames, hop).max(axis=1)
    denv = np.maximum(np.diff(env), 0)
    if denv.std() < 1e-6:
        return None
    denv = denv - denv.mean()
    ac = np.correlate(denv, denv, mode="full")[len(denv) - 1:]
    fps = rate / hop
    lo, hi = int(fps * 60 / 200), int(fps * 60 / 60)  # 60..200 bpm
    if hi >= len(ac) or lo < 1:
        return None
    lag = lo + int(np.argmax(ac[lo:hi]))
    peak = ac[lag]
    if peak <= 0 or peak < 0.25 * ac[0]:
        return None  # unreliable
    return round(60.0 * fps / lag, 1)


_NOTE_NAMES = ["C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B"]


def _estimate_pitch(mono: np.ndarray, rate: int) -> tuple[str | None, float | None]:
    """Autocorrelation pitch detection on the loudest 0.5 s segment.
    Returns (note name like 'D#2', frequency) or (None, None) if not tonal."""
    if len(mono) < rate // 4:
        return None, None
    win = min(len(mono), rate // 2)
    hop = max(1, (len(mono) - win) // 8)
    starts = range(0, max(len(mono) - win, 1), hop)
    best_start = max(starts, key=lambda s: float(np.abs(mono[s:s + win]).mean()))
    seg = mono[best_start:best_start + win].astype(np.float64)
    seg -= seg.mean()
    if seg.std() < 1e-5:
        return None, None
    ac = np.correlate(seg, seg, mode="full")[win - 1:]
    lo = int(rate / 1000)  # 1000 Hz max
    hi = int(rate / 40)    # 40 Hz min
    if hi >= len(ac) or lo >= hi:
        return None, None
    lag = lo + int(np.argmax(ac[lo:hi]))
    if ac[lag] < 0.35 * ac[0]:  # not periodic enough
        return None, None
    freq = rate / lag
    midi = int(round(69 + 12 * np.log2(freq / 440.0)))
    if not 12 <= midi <= 108:
        return None, None
    return f"{_NOTE_NAMES[midi % 12]}{midi // 12 - 1}", round(freq, 2)


def analyse_asset(asset: Asset) -> dict:
    warnings: list[str] = []
    path = Path(asset.original_path)
    analysis: dict = {"analysis_version": ANALYSIS_VERSION, "warnings": warnings}

    try:
        data, rate = read_audio(path)
    except AudioReadError as e:
        analysis["error"] = str(e)
        asset_repo.update_metadata(asset.id, analysis_status="failed")
        _store(asset.id, analysis)
        return analysis

    mono = data.mean(axis=1)
    n = len(mono)
    duration = n / rate if rate else 0.0
    rms = float(np.sqrt(np.mean(np.square(mono)))) if n else 0.0
    peak = float(np.max(np.abs(mono))) if n else 0.0

    # silence at edges (below -48 dB)
    thresh = 10 ** (-48 / 20)
    loud = np.flatnonzero(np.abs(mono) > thresh)
    silence_start = float(loud[0] / rate) if loud.size else duration
    silence_end = float((n - 1 - loud[-1]) / rate) if loud.size else duration

    # transient density: normalized count of strong onsets per second
    hop = 512
    frames = n // hop
    transient_density = None
    if frames > 4:
        env = np.abs(mono[:frames * hop]).reshape(frames, hop).max(axis=1)
        denv = np.diff(env)
        onsets = int(np.sum(denv > (denv.std() * 2 + 1e-9)))
        transient_density = round(onsets / duration, 2) if duration > 0 else None

    bpm = sample_names.bpm_of(asset.filename)
    bpm_source = "filename" if bpm else None
    if bpm is None:
        bpm = _estimate_bpm_autocorr(mono, rate)
        bpm_source = "autocorrelation" if bpm else None
    if bpm is None:
        warnings.append("bpm could not be estimated reliably")

    key = sample_names.key_of(asset.filename)
    pitch_note, pitch_freq = _estimate_pitch(mono, rate)
    if key is None and pitch_note is not None:
        key = pitch_note[:-1] if pitch_note[-1].isdigit() else pitch_note
    if key is None:
        warnings.append("key/pitch could not be detected reliably")

    # loopability: audible right up to both edges and >= 1 bar long
    loopability = None
    if duration > 0:
        edge_silence = silence_start + silence_end
        loopability = round(max(0.0, 1.0 - edge_silence / max(duration, 0.1))
                            * (1.0 if duration >= 1.5 else 0.5), 2)

    kind = sample_names.kind_of(asset.filename)
    sound_type = None if kind == "other" else kind

    # content classification for the AI planner: vocals vs instrumental,
    # acapella, energy — pitched-voice ratio in the singing band + onsets
    f0 = frame_f0(mono, rate, lo_hz=85, hi_hz=500)
    voiced = float(np.mean(f0 > 0)) if len(f0) else 0.0
    fname = asset.filename.lower()
    has_vocals = (voiced > 0.35 and (transient_density or 0) < 6) \
        or any(k in fname for k in ("vocal", "acapella", "voice", "vox"))
    is_acapella = has_vocals and ((transient_density or 0) < 1.5
                                  or "acapella" in fname)
    energy = ("high-energy" if rms > 0.18 or (transient_density or 0) > 5
              else "mellow" if rms < 0.06 else None)

    vibe_tags = [t for t in (
        sound_type,
        "loop" if (loopability or 0) > 0.85 and duration > 1.5 else None,
        "one-shot" if duration < 1.5 else None,
        "vocals" if has_vocals else "instrumental",
        "acapella" if is_acapella else None,
        energy,
    ) if t]

    # content-based tags + semantic embedding (CLAP hears the audio itself —
    # essential for cryptically named samples). Optional and graceful.
    from . import audio_tagging
    if audio_tagging.available():
        tagged = audio_tagging.tag_audio(mono, rate)
        if tagged:
            analysis["content_tags"] = tagged["content_tags"]
            analysis["clap_embedding"] = tagged["clap_embedding"]
            vibe_tags = list(dict.fromkeys(
                [*vibe_tags, *tagged["content_tags"]]))

    desc_parts = [f"{duration:.2f}s", f"{data.shape[1]}ch @ {rate}Hz"]
    if bpm:
        desc_parts.append(f"~{bpm:g} BPM ({bpm_source})")
    if key:
        desc_parts.append(f"key {key}")
    if sound_type:
        desc_parts.append(sound_type)
    generated_description = ", ".join(desc_parts)

    analysis.update({
        "duration": round(duration, 4),
        "sample_rate": rate,
        "channels": int(data.shape[1]),
        "loudness_rms": round(rms, 5),
        "peak_level": round(peak, 5),
        "estimated_bpm": bpm,
        "bpm_source": bpm_source,
        "estimated_key": key,
        "pitch_range": ({"note": pitch_note, "frequency": pitch_freq}
                        if pitch_note else None),
        "transient_density": transient_density,
        "silence_start": round(silence_start, 4),
        "silence_end": round(silence_end, 4),
        "loopability_estimate": loopability,
        "sound_type_guess": sound_type,
        "has_vocals": has_vocals,
        "is_acapella": is_acapella,
        "voiced_ratio": round(voiced, 3),
        "vibe_tags": vibe_tags,
        "generated_description": generated_description,
    })
    _store(asset.id, analysis)
    asset_repo.update_metadata(asset.id, analysis_status="analysed",
                               generated_description=generated_description)
    return analysis


def _store(asset_id: str, analysis: dict) -> None:
    get_db().execute(
        "INSERT INTO sample_analyses (asset_id, analysis) VALUES (?, ?) "
        "ON CONFLICT(asset_id) DO UPDATE SET analysis=excluded.analysis",
        (asset_id, json.dumps(analysis)))
    get_db().commit()


def get_analysis(asset_id: str) -> dict | None:
    row = get_db().execute(
        "SELECT analysis FROM sample_analyses WHERE asset_id=?",
        (asset_id,)).fetchone()
    return json.loads(row["analysis"]) if row else None


def search_assets(*, text: str | None = None, tags: list[str] | None = None,
                  bpm_min: float | None = None, bpm_max: float | None = None,
                  key: str | None = None, asset_type: str | None = None) -> list[dict]:
    results = []
    for asset in asset_repo.list_assets(asset_type, include_missing=False):
        analysis = get_analysis(asset.id)
        if text:
            haystack = " ".join([asset.filename, asset.user_description,
                                 asset.generated_description,
                                 " ".join(asset.tags)]).lower()
            if not all(w in haystack for w in text.lower().split()):
                continue
        if tags:
            asset_tags = {t.lower() for t in asset.tags}
            asset_tags |= {t.lower() for t in (analysis or {}).get("vibe_tags", [])}
            if not all(t.lower() in asset_tags for t in tags):
                continue
        bpm = (analysis or {}).get("estimated_bpm")
        if bpm_min is not None and (bpm is None or bpm < bpm_min):
            continue
        if bpm_max is not None and (bpm is None or bpm > bpm_max):
            continue
        if key:
            akey = ((analysis or {}).get("estimated_key") or "").lower()
            if not akey.startswith(key.lower()):
                continue
        d = asset.model_dump()
        d["analysis"] = analysis
        results.append(d)
    return results


def trusted_bpm(filename: str, analysis: dict) -> float | None:
    """The tempo of a sample, or None when it is only a guess. A measured
    tempo counts when the sample lasts whole bars at that tempo."""
    named = sample_names.bpm_of(filename)
    if named:
        return named
    bpm, seconds = analysis.get("estimated_bpm"), analysis.get("duration")
    if not bpm or not seconds:
        return None
    bars = seconds * bpm / 240
    return float(bpm) if bars > 0.9 and abs(bars - round(bars)) < 0.02 else None


# tonal kinds: for these a measured pitch says something about the key
_TONAL = {"bass", "melody", "keys", "guitar", "orchestra", "vocal"}


def browse() -> list[dict]:
    """Every sample in one short line, for the lists people choose from."""
    rows = get_db().execute(
        "SELECT a.id, a.filename, a.tags, a.user_description, a.analysis_status,"
        " json_extract(s.analysis, '$.duration') AS duration,"
        " json_extract(s.analysis, '$.estimated_bpm') AS estimated_bpm,"
        " json_extract(s.analysis, '$.estimated_key') AS estimated_key"
        " FROM assets a LEFT JOIN sample_analyses s ON s.asset_id = a.id"
        " WHERE a.asset_type = 'sample' AND a.is_missing = 0"
        " ORDER BY a.filename COLLATE NOCASE").fetchall()
    out = []
    for r in rows:
        name = r["filename"]
        kind = sample_names.kind_of(name)
        bpm = trusted_bpm(name, dict(r))
        seconds = r["duration"]
        out.append({
            "id": r["id"], "filename": name,
            "title": sample_names.title_of(name), "kind": kind,
            "bpm": bpm,
            "key": sample_names.key_of(name)
            or (r["estimated_key"] if kind in _TONAL else None),
            "seconds": round(seconds, 2) if seconds else None,
            "loop": "loop" in name.lower() or bool(bpm and (seconds or 2) > 1.5),
            "tags": json.loads(r["tags"]), "note": r["user_description"]})
    return out


_background = threading.Lock()


def analyse_pending() -> int:
    """Listen to new samples in the background: length, tempo, key. Returns
    how many are still to do."""
    todo = [a for a in asset_repo.list_assets("sample", include_missing=False)
            if a.analysis_status == "pending"]

    def work() -> None:
        try:
            for asset in todo:
                try:
                    analyse_asset(asset)
                except Exception:  # noqa: BLE001 - one bad file, not the rest
                    log.exception("cannot analyse %s", asset.filename)
                    asset_repo.update_metadata(asset.id, analysis_status="failed")
        finally:
            _background.release()

    if todo and _background.acquire(blocking=False):
        if os.environ.get("MITY_NO_BACKGROUND"):
            work()
            return 0
        threading.Thread(target=work, name="analyse-samples", daemon=True).start()
    return len(todo)
