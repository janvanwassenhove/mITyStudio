"""The settings each effect really has: (default, lowest, highest).

One source for the renderer, the AI (in the operation list) and the sliders in
the studio. Without it the AI made names up (`low_shelf_db`), the renderer
ignored them and the effect did nothing.
"""
from __future__ import annotations

EFFECT_PARAMS: dict[str, dict[str, tuple[float, float, float]]] = {
    "gain": {"gain_db": (0, -24, 24)},
    "pan": {"position": (0, -1, 1)},
    "eq": {"low_gain_db": (0, -24, 24), "mid_gain_db": (0, -24, 24),
           "high_gain_db": (0, -24, 24), "low_freq": (200, 20, 2000),
           "mid_freq": (1000, 100, 8000), "mid_q": (1, 0.2, 8),
           "high_freq": (4000, 500, 16000)},
    "compressor": {"threshold_db": (-18, -60, 0), "ratio": (4, 1, 20),
                   "makeup_db": (0, 0, 24),
                   "attack_seconds": (0.01, 0.001, 0.5),
                   "release_seconds": (0.15, 0.01, 2)},
    "reverb": {"mix": (0.25, 0, 1), "decay": (0.5, 0.1, 0.95),
               "predelay_seconds": (0.015, 0, 0.2)},
    "deesser": {"amount": (0.5, 0, 1)},
    "doubler": {"mix": (0.25, 0, 1)},
    "delay": {"mix": (0.3, 0, 1), "time_seconds": (0.3, 0.01, 2),
              "feedback": (0.35, 0, 0.9)},
    "distortion": {"drive": (3, 1, 30), "mix": (1, 0, 1)},
    "robot": {"mix": (1, 0, 1), "carrier_hz": (55, 10, 400),
              "crush": (0.15, 0, 1)},
    "telephone": {"drive": (1.5, 1, 10), "low_freq": (300, 50, 2000),
                  "high_freq": (3400, 1000, 10000)},
    "chorus": {"mix": (0.5, 0, 1), "depth_ms": (8, 1, 20),
               "rate_hz": (0.8, 0.05, 8)},
    "autotune": {"strength": (1, 0, 1), "speed": (0.8, 0.05, 1),
                 "root": (0, 0, 11), "minor": (0, 0, 1)},
    "punch": {"amount": (0.35, 0, 1)},
    "amp": {"drive": (2, 1, 20), "mix": (1, 0, 1)},
    "rotary": {"mix": (0.7, 0, 1), "rate_hz": (0.9, 0.3, 8)},
    "tremolo": {"amount": (0.35, 0, 1), "rate_hz": (4.5, 0.2, 12)},
    "wah": {"mix": (0.6, 0, 1)},
    "echo_ends": {"mix": (0.25, 0, 1), "time_seconds": (0.5, 0.01, 2),
                  "feedback": (0.35, 0.05, 0.9)},
    "kick_room": {"amount_db": (3, 0, 18), "release_seconds": (0.12, 0.03, 1)},
}

# names other tools use for the same knob
_ALIASES = {
    "low_shelf_db": "low_gain_db", "low_db": "low_gain_db",
    "low_shelf_hz": "low_freq", "mid_db": "mid_gain_db", "mid_hz": "mid_freq",
    "high_shelf_db": "high_gain_db", "high_db": "high_gain_db",
    "presence_db": "high_gain_db", "high_shelf_hz": "high_freq",
    "presence_hz": "high_freq", "makeup_gain_db": "makeup_db",
    "wet": "mix", "time": "time_seconds", "delay_seconds": "time_seconds",
}


def known_params(effect_type: str, params: dict) -> tuple[dict[str, float], list[str]]:
    """(settings this effect has, within range; names it does not have)."""
    spec = EFFECT_PARAMS[effect_type]
    good: dict[str, float] = {}
    unknown: list[str] = []
    for name, value in params.items():
        real = name if name in spec else _ALIASES.get(name, "")
        if real not in spec and name.endswith("_ms"):      # attack_ms and such
            real, value = name[:-3] + "_seconds", float(value) / 1000
        if real not in spec:
            unknown.append(name)
            continue
        _, low, high = spec[real]
        # an exact name beats another tool's name for the same knob
        if name == real or real not in good:
            good[real] = min(max(float(value), low), high)
    return good, unknown


def describe() -> str:
    """For the AI: every effect with its settings and range."""
    return "; ".join(
        f"{fx}: " + ", ".join(f"{k} {lo:g}..{hi:g} (default {d:g})"
                              for k, (d, lo, hi) in spec.items())
        for fx, spec in EFFECT_PARAMS.items())
