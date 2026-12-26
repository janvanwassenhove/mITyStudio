"""Making a voice: is this recording usable, and is there enough of it?"""
from __future__ import annotations

from pathlib import Path

import numpy as np

from .audio_io import AudioReadError, read_audio


def qa_take(path: Path) -> dict:
    """Quality-check one recorded take. verdict: pass | warn | fail."""
    issues: list[str] = []
    tips: list[str] = []
    codes: list[str] = []   # stable ids the UI translates
    try:
        data, rate = read_audio(path)
    except AudioReadError as e:
        return {"verdict": "fail", "issues": [f"unreadable audio: {e}"],
                "tips": ["try recording again"], "issue_codes": ["unreadable"]}
    mono = data.mean(axis=1)
    n = len(mono)
    duration = n / rate if rate else 0.0

    peak = float(np.abs(mono).max()) if n else 0.0
    clip_ratio = float(np.mean(np.abs(mono) > 0.985)) if n else 0.0
    rms = float(np.sqrt(np.mean(mono ** 2))) if n else 0.0
    rms_db = 20 * np.log10(rms + 1e-9)

    # noise floor: 10th percentile of 50 ms frame RMS — only meaningful when
    # the take has pauses (a continuously sung tone has no floor to measure)
    frame = max(int(0.05 * rate), 1)
    frames = n // frame
    noise_db = -90.0
    has_pauses = False
    if frames > 4:
        fr = np.sqrt(np.mean(mono[:frames * frame].reshape(frames, frame) ** 2, axis=1))
        noise_db = float(20 * np.log10(np.percentile(fr, 10) + 1e-9))
        med_db = float(20 * np.log10(np.median(fr) + 1e-9))
        has_pauses = noise_db < med_db - 12

    silence_ratio = float(np.mean(np.abs(mono) < 0.01)) if n else 1.0

    if duration < 1.5:
        issues.append("too short")
        tips.append("read the whole text")
        codes.append("too_short")
    if clip_ratio > 0.001:
        issues.append("clipping detected")
        tips.append("lower the microphone gain or move back a little")
        codes.append("clipping")
    if rms_db < -34:
        issues.append("very quiet")
        tips.append("move closer to the microphone or speak up a little")
        codes.append("quiet")
    if has_pauses and noise_db > -35:
        issues.append("noisy background")
        tips.append("find a quieter spot or turn off fans/music")
        codes.append("noisy")
    if silence_ratio > 0.65:
        issues.append("mostly silence")
        tips.append("check that the right microphone is on")
        codes.append("silence")

    hard = {"clipping detected", "unreadable audio", "mostly silence", "too short"}
    verdict = ("fail" if any(i in hard for i in issues)
               else "warn" if issues else "pass")
    return {"verdict": verdict, "issues": issues, "tips": tips,
            "issue_codes": codes,
            "duration": round(duration, 2), "peak": round(peak, 3),
            "rms_db": round(rms_db, 1), "noise_floor_db": round(noise_db, 1),
            "clip_ratio": round(clip_ratio, 5)}


# --------------------------------------------------------------------------
# is there enough to sing with?
# --------------------------------------------------------------------------

ENOUGH_SECONDS = 12.0      # what the singing voice listens to


def profile_confidence(profile, recordings: list[dict]) -> dict:
    """What the recordings are good for. The singing voice needs one clean
    stretch of about twelve seconds; more material gives it a better choice."""
    minutes = sum(r.get("minutes", 0.0) for r in recordings)
    longest = max((r.get("minutes", 0.0) for r in recordings), default=0.0)
    codes: list[str] = []      # stable ids the UI translates
    if minutes * 60 < ENOUGH_SECONDS:
        score = 0.6 * minutes * 60 / ENOUGH_SECONDS
        codes.append("too_short")
    elif longest * 60 < ENOUGH_SECONDS:
        score = 0.75           # has to be pieced together
        codes.append("short_takes")
    else:
        score = 1.0
        codes.append("enough_audio")
    return {"score": round(score, 2), "minutes": round(minutes, 1),
            "note_codes": codes, "vocal_range": profile.vocal_range or ""}
