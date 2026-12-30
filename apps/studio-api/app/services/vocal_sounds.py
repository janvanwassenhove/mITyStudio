"""Ready-made vocal sounds: what a sound engineer would put on a voice, per
kind of song. Each is an ordinary list of effects, so everything can still be
changed by hand afterwards."""
from __future__ import annotations

from ..models.song import Effect, SongProject, Track
from .singer.styles import STYLES, style_of

# marks effects placed by the studio: the next one takes their place, the
# user's own effects stay (also used by mixing.py)
AUTO = "auto_mix"


def _eq(low: float, mid: float, high: float, mid_freq: float = 2800) -> tuple:
    return ("eq", {"low_gain_db": low, "low_freq": 150, "mid_gain_db": mid,
                   "mid_freq": mid_freq, "high_gain_db": high,
                   "high_freq": 8500})


def _comp(threshold: float, ratio: float, makeup: float) -> tuple:
    return ("compressor", {"threshold_db": threshold, "ratio": ratio,
                           "makeup_db": makeup, "attack_seconds": 0.008,
                           "release_seconds": 0.15})


def _room(mix: float, decay: float, predelay: float = 0.02) -> tuple:
    return ("reverb", {"mix": mix, "decay": decay,
                       "predelay_seconds": predelay})


# the last word of a line comes back in the silence after it
_ENDS = ("echo_ends", {"mix": 0.25, "time_seconds": 0.5, "feedback": 0.35})

# The makeup gains are set so that a voice comes out of every sound equally
# loud (about -14 dB), above the instruments. Measure again after a change.
_POP = [_eq(-4, 1.5, 3), ("deesser", {"amount": 0.5}), _comp(-24, 3.5, 8),
        ("doubler", {"mix": 0.2}), _ENDS, _room(0.13, 0.5, 0.03)]

SOUNDS: dict[str, list[tuple[str, dict]]] = {
    "dry": [_eq(-3, 0, 1), _comp(-20, 2.5, 4.5)],
    "pop": _POP,
    "intimate": [_eq(-1, 0, 2.5), ("deesser", {"amount": 0.6}),
                 _comp(-24, 3, 8), _room(0.08, 0.35)],
    "warm": [_eq(1, -1, 0.5, 3500), ("deesser", {"amount": 0.3}),
             _comp(-20, 2.5, 5.5), _room(0.15, 0.5)],
    "rock": [_eq(-4, 3, 1.5, 2500), _comp(-26, 5, 7.5),
             ("distortion", {"drive": 2.5, "mix": 0.2}),
             ("doubler", {"mix": 0.15}), _ENDS, _room(0.1, 0.4)],
    # shouted into a cheap microphone in a small room
    "punk": [_eq(-6, 4, 1.5, 2200), _comp(-28, 7, 3.5),
             ("distortion", {"drive": 6, "mix": 0.4}),
             ("doubler", {"mix": 0.3}), _room(0.07, 0.25, 0.01)],
    "hiphop": [_eq(-3, 2, 2.5, 3500), ("deesser", {"amount": 0.5}),
               _comp(-26, 5, 9.5), ("doubler", {"mix": 0.3}),
               ("delay", {"mix": 0.35, "time_seconds": 0.25, "feedback": 0.3}),
               _room(0.05, 0.3)],
    "hall": [_eq(-2, 0, 1.5), ("deesser", {"amount": 0.4}), _comp(-20, 2.5, 6.5),
             _room(0.26, 0.8, 0.04)],
    "autotune": _POP,          # with the pitch drawn hard to the notes
    "telephone": [("telephone", {}), _comp(-22, 4, 5.5)],
}
HARD_TUNE = 1.0


def _delay_in_time(project: SongProject, params: dict) -> dict:
    """An echo belongs on the beat: the eighth note closest to its length."""
    if "time_seconds" not in params:
        return params
    eighth = 30 / project.bpm
    times = max(1, round(params["time_seconds"] / eighth))
    return {**params, "time_seconds": round(times * eighth, 4)}


def effects_of(project: SongProject, sound: str) -> list[Effect]:
    return [Effect(effect_type=kind,  # type: ignore[arg-type]
                   params={**_delay_in_time(project, params), AUTO: 1})
            for kind, params in SOUNDS[sound]]


def fitting_sound(project: SongProject, track: Track) -> str:
    """The user's choice, else what suits the way of singing or the song."""
    if track.vocal_sound in SOUNDS:
        return track.vocal_sound
    style = track.vocal_genre or style_of(project.style)
    return STYLES[style][2] if style in STYLES else "pop"


def put_on(project: SongProject, track: Track, sound: str) -> None:
    """Give a track this sound; "" is the one that fits the song."""
    if sound and sound not in SOUNDS:
        raise ValueError(f"unknown vocal sound {sound!r}")
    before = track.vocal_sound
    track.vocal_sound = sound
    if sound == "autotune":
        track.vocal_tune = HARD_TUNE
    elif before == "autotune" and track.vocal_tune == HARD_TUNE:
        track.vocal_tune = 0.0
    own = [e for e in track.effects.effects if not e.params.get(AUTO)]
    track.effects.effects = effects_of(
        project, fitting_sound(project, track)) + own
