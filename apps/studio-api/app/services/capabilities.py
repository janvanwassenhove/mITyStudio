"""Detect optional external tools (FluidSynth, ffmpeg) without crashing.

The desktop app bootstraps its own copies and points at them via
MITY_FLUIDSYNTH_PATH / MITY_FFMPEG_PATH; PATH lookup is the dev fallback.
"""
from __future__ import annotations

import os
import shutil


def _tool(env_var: str, name: str) -> str | None:
    override = os.environ.get(env_var)
    if override and os.path.exists(override):
        return override
    return shutil.which(name)


def detect_capabilities() -> dict:
    return {
        "fluidsynth": fluidsynth_path() is not None,
        "ffmpeg": ffmpeg_path() is not None,
        # notes and words -> singing (services/singer), installed on demand
        "singing": singing_available(),
        # local face identification for voice profiles (OpenCV YuNet+SFace);
        # false until the ~37 MB models are downloaded on demand
        "face_id": face_id_available(),
    }


def face_id_available() -> bool:
    try:
        from .face_id import available
        return available()
    except Exception:  # noqa: BLE001 — a missing model must not 500 /health
        return False


def singing_available() -> bool:
    try:
        from .singer import available
        return available()
    except Exception:  # noqa: BLE001 - a broken install must not 500 /health
        return False


def fluidsynth_path() -> str | None:
    return _tool("MITY_FLUIDSYNTH_PATH", "fluidsynth")


def ffmpeg_path() -> str | None:
    return _tool("MITY_FFMPEG_PATH", "ffmpeg")
