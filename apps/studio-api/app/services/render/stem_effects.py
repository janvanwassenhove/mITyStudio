"""A track as it sounds in the song: its stem with its effects.

The studio and the final mix use the same audio, so what you hear while
working is what you export. The result is kept on disk: autotune and reverb
over a whole song take seconds."""
from __future__ import annotations

import hashlib
import json
import os
import re
import uuid
from pathlib import Path

import numpy as np
import soundfile as sf

from ...config import get_config
from ...models.song import SongProject, StemRef, Track
from ..audio_io import read_audio, resample_linear, to_stereo
from .effects import apply_effect_chain, limit

RATE = 44100
# raise when an effect sounds different, so kept audio is made again
EFFECTS_VERSION = 2


def _folder() -> Path:
    return get_config().analysis_cache_dir / "effects"


def _kicks(project: SongProject) -> tuple[float, ...]:
    """When the bass drum plays, in seconds."""
    from .. import timing
    beats = {round(c.start_beat + n.start_beat, 3)
             for t in project.tracks if t.track_type == "drums" and not t.mute
             for c in t.clips for n in c.note_events if n.midi_note in (35, 36)}
    return tuple(round(timing.beats_to_seconds(project, b), 4)
                 for b in sorted(beats))


def stem_as_heard(project: SongProject, track: Track, stem: StemRef
                  ) -> tuple[Path, list[str]]:
    """The audio file of this track with its effects, and warnings."""
    source = get_config().root / stem.path
    active = [e.model_dump(exclude={"id"}) for e in track.effects.effects
              if e.enabled]
    if not active or not source.exists():
        return source, []
    kicks = _kicks(project) if any(
        e["effect_type"] == "kick_room" for e in active) else ()
    stat = source.stat()
    key = hashlib.sha256(json.dumps(
        [EFFECTS_VERSION, stem.path, stat.st_mtime_ns, stat.st_size, active,
         *([kicks] if kicks else [])],
        sort_keys=True).encode()).hexdigest()[:16]
    owner = re.sub(r"[^\w-]", "_",
                   f"{project.id}_{track.id}_{stem.stem_type}")
    out = _folder() / f"{owner}_{key}.wav"
    notes = out.with_suffix(".json")
    if out.exists():
        out.touch()
        return out, json.loads(notes.read_text(encoding="utf-8")) \
            if notes.exists() else []

    data, rate = read_audio(source)
    data = resample_linear(to_stereo(data), rate, RATE)
    data, warnings = apply_effect_chain(data, RATE, track.effects, kicks)
    out.parent.mkdir(parents=True, exist_ok=True)
    part = out.with_name(f"{out.stem}.{uuid.uuid4().hex[:6]}.part.wav")
    # 24 bits, and room above full scale is not needed after this: an effect
    # that overshoots is held back here instead of being cut off. Turning the
    # whole track down for one peak would bury it in the mix.
    if len(data) and float(np.abs(data).max()) > 1.0:
        data = limit(data.astype(np.float32), RATE, 0.99)
    sf.write(part, data, RATE, subtype="PCM_24")
    if warnings:
        notes.write_text(json.dumps(warnings), encoding="utf-8")
    os.replace(part, out)
    _forget(owner, keep=6)
    return out, warnings


def track_audio(project: SongProject, track: Track, stem: StemRef
                ) -> tuple[np.ndarray, list[str]]:
    """Stereo audio of a track at RATE with its effects, level and place."""
    path, warnings = stem_as_heard(project, track, stem)
    data, rate = read_audio(path)
    data = resample_linear(to_stereo(data), rate, RATE) * track.volume
    # constant-power pan
    angle = (np.clip(track.pan, -1, 1) + 1) * np.pi / 4
    data[:, 0] *= np.cos(angle) * np.sqrt(2)
    data[:, 1] *= np.sin(angle) * np.sqrt(2)
    return data, warnings


def _forget(owner: str, keep: int) -> None:
    """Only the last few settings of a track are kept."""
    files = sorted(_folder().glob(f"{owner}_*.wav"),
                   key=lambda p: p.stat().st_mtime, reverse=True)
    for old in files[keep:]:
        try:
            old.unlink()
            old.with_suffix(".json").unlink(missing_ok=True)
        except OSError:
            pass            # being played right now; next time
