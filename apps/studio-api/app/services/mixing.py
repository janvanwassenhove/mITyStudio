"""Deterministic mixing + song ending (docs/song-quality.md).

Two things a freshly generated song was missing, both because they were
gated behind the LLM critic that only fires when metrics flag a problem — a
"structurally complete" song therefore got neither:

- **A mix.** Every track defaulted to unity gain, dead-centre, no effects,
  so the vocal fought the band and nothing had space. `apply_default_mix`
  gives each track a level and pan by its role (vocal on top, bass and kick
  solid in the centre, chordal beds ducked, colour instruments panned for
  width) plus a *small* set of effects that earn their place — light reverb
  and gentle compression on the voice, a tightening compressor on the bass.

- **An ending.** The last bar just stopped at full energy, so the song cut
  off abruptly. `apply_ending` fades the intro in and the final section out
  so it resolves instead of slamming shut.

Both are pure functions over the project model — no LLM, no rendering — so
they run in the pipeline unconditionally and are also exposed as chat ops.
They are idempotent: re-running replaces the mix effects this module owns
(tagged via Effect params) rather than stacking new ones, and never touches
effects a user added by hand.
"""
from __future__ import annotations

import logging

from ..models.song import Effect, SongProject, Track
from . import vocal_sounds

log = logging.getLogger(__name__)

# marks the effects this module manages, so a re-mix replaces them instead of
# stacking and a user's own effects are left alone
AUTO = _AUTO = vocal_sounds.AUTO

# per-track-type level (0-2, 1.0 = unity) and whether it may be panned for
# width. The lead vocal sits on top; low end and kick stay centred; chordal
# beds and colour instruments sit under the lead.
_ROLE = {
    "lead_vocal":   {"vol": 1.0,  "pan": False},
    "backing_vocal": {"vol": 0.72, "pan": True},
    "drums":        {"vol": 0.94, "pan": False},
    "bass":         {"vol": 0.9,  "pan": False},
    "keys":         {"vol": 0.74, "pan": True},
    "guitar":       {"vol": 0.76, "pan": True},
    "strings":      {"vol": 0.66, "pan": True},
    "brass":        {"vol": 0.72, "pan": True},
    "synth":        {"vol": 0.72, "pan": True},
    "fx":           {"vol": 0.6,  "pan": True},
    "sample":       {"vol": 0.82, "pan": True},
    "band":         {"vol": 1.0,  "pan": False},
}
# The layer the studio adds under the choruses: felt more than heard.
_BED = 0.34
# Under a lead voice the instruments step back, or the words drown.
_DUCK = 0.78
_FULL_BAND = 4         # more parts than this share the same room


def duck(project: SongProject, track_type: str) -> float:
    """How far this kind of track steps back in this song (1 = not)."""
    if track_type in ("lead_vocal", "backing_vocal", "band"):
        return 1.0
    sung = any(t.track_type == "lead_vocal" for t in project.tracks)
    crowd = 1.0
    if project.mix_settings.leveled:
        parts = sum(1 for t in project.tracks if t.clips and not t.made_by
                    and t.track_type not in ("lead_vocal", "backing_vocal",
                                             "band", "fx"))
        crowd = min(1.0, (_FULL_BAND / max(parts, 1)) ** 0.5)
    return (_DUCK if sung else 1.0) * crowd


# gentle spread positions handed out to pannable tracks in turn
_PAN_SLOTS = [-0.35, 0.35, -0.2, 0.2, -0.5, 0.5]


# How much of the room each part gets. Everyone stands in the same room (one
# decay per genre), which makes separate instruments sound like one band.
# Bass stays dry: low notes in a room turn to mud.
_ROOM = {"drums": 0.07, "keys": 0.12, "guitar": 0.12, "synth": 0.12,
         "strings": 0.2, "brass": 0.15}


_PUNCH = {"jazz": 0.0, "bossa": 0.0, "ambient": 0.0, "ballad": 0.2}
_DRIVE = {"rock": 5.0, "jazz": 1.3, "bossa": 1.3, "ballad": 1.5, "ambient": 1.3}
_ELECTRONIC = ("dance", "synthwave")


def _instrument_effects(track: Track, genre: str, kicks: bool) -> list[Effect]:
    """What a player of this instrument brings along: at most one or two."""
    from . import real_sounds
    kind, own = real_sounds.kind_of(track)
    fx: list[tuple[str, dict]] = []
    if track.track_type == "drums":
        if amount := _PUNCH.get(genre, 0.35):
            fx.append(("punch", {"amount": amount}))
    elif track.track_type == "guitar" and kind == "electric":
        if genre == "funk":
            fx.append(("wah", {"mix": 0.5}))
        if own:       # recorded from the guitar itself; a bank has its amp in it
            fx.append(("amp", {"drive": _DRIVE.get(genre, 2.0)}))
    elif kind == "organ":
        fx.append(("rotary", {"rate_hz": 6.5 if genre in (
            "rock", "funk", "soul") else 0.9, "mix": 0.7}))
    elif kind == "epiano":
        fx.append(("tremolo", {"rate_hz": 4.5, "amount": 0.3}))
    if kicks and genre in _ELECTRONIC \
            and track.track_type in ("bass", "synth", "strings", "keys"):
        # the breathing that belongs to dance music
        fx.append(("kick_room", {"amount_db": 7.0, "release_seconds": 0.25}))
    elif kicks and track.track_type == "bass":
        fx.append(("kick_room", {"amount_db": 3.0, "release_seconds": 0.12}))
    return [Effect(effect_type=k, params={**p, _AUTO: 1})  # type: ignore[arg-type]
            for k, p in fx]


def _auto_effects_for(track_type: str, genre: str,
                      sung: bool = False) -> list[Effect]:
    """The few effects a role genuinely benefits from — never a stack."""
    spacey = genre in ("ambient", "ballad", "synthwave", "soul")
    fx: list[Effect] = []
    if track_type in _ROOM and track_type != "drums":
        # leave the low end to bass and kick, and the words to the singer
        fx.append(Effect(effect_type="eq", params={
            "low_gain_db": -9.0, "low_freq": 130.0,
            "mid_gain_db": -2.5 if sung else 0.0, "mid_freq": 2500.0,
            "mid_q": 1.0, _AUTO: 1}))
    if track_type == "bass":
        fx.append(Effect(effect_type="compressor", params={
            "threshold_db": -20.0, "ratio": 4.0, "attack_seconds": 0.02,
            "release_seconds": 0.12, "makeup_db": 2.0, _AUTO: 1}))
    elif track_type in _ROOM:
        fx.append(Effect(effect_type="reverb", params={
            "mix": min(_ROOM[track_type] * (1.6 if spacey else 1.0), 0.3),
            "decay": 0.5 if spacey else 0.3, _AUTO: 1}))
    elif track_type == "fx":
        fx.append(Effect(effect_type="reverb",
                         params={"mix": 0.35, "decay": 0.7, _AUTO: 1}))
    return fx


def _strip_auto(track: Track) -> list[Effect]:
    """Keep the user's own effects, drop the ones we placed before."""
    return [e for e in track.effects.effects if not e.params.get(_AUTO)]


def apply_default_mix(project: SongProject) -> list[str]:
    """Give every track a role-appropriate level, pan and (where it helps)
    an effect. Idempotent. Returns human-readable log lines."""
    from .genres import genre_profile
    genre = genre_profile(project).family
    log_lines: list[str] = []
    pan_i = 0
    sung = any(t.track_type == "lead_vocal" for t in project.tracks)
    kicks = any(n.midi_note in (35, 36) for t in project.tracks
                if t.track_type == "drums" for c in t.clips
                for n in c.note_events)
    # these levels assume instruments that are equally loud by themselves
    project.mix_settings.leveled = True
    for t in project.tracks:
        role = _ROLE.get(t.track_type)
        if role is None:
            continue
        from . import preferences
        level = _BED if t.made_by == "bed" else preferences.role_volume(
            t.track_type, role["vol"])
        t.volume = round(level * duck(project, t.track_type), 4)
        if role["pan"] and not t.double and not t.made_by:
            t.pan = _PAN_SLOTS[pan_i % len(_PAN_SLOTS)]
            pan_i += 1
        else:
            t.pan = 0.0
        kept = _strip_auto(t)
        if t.track_type in ("lead_vocal", "backing_vocal"):
            vocal_sounds.put_on(project, t, t.vocal_sound)
            if t.track_type == "backing_vocal" and not t.vocal_sound:
                # behind the lead: more room around it, no echo of its own
                t.effects.effects = [
                    e for e in t.effects.effects if e.effect_type
                    != "echo_ends" or not e.params.get(_AUTO)]
                for e in t.effects.effects:
                    if e.effect_type == "reverb" and e.params.get(_AUTO):
                        e.params["mix"] = min(e.params["mix"] * 2, 0.35)
        else:
            # the instrument with its own effects first, then its place in the
            # room
            t.effects.effects = kept + _instrument_effects(t, genre, kicks) \
                + _auto_effects_for(t.track_type, genre, sung)
        log_lines.append(f"{t.name}: vol {t.volume:g}, pan {t.pan:g}"
                         + (f", +{len(t.effects.effects) - len(kept)} fx"
                            if len(t.effects.effects) > len(kept) else ""))
    # keep headroom for the limiter: master a touch below unity on big mixes
    audible = sum(1 for t in project.tracks
                  if t.track_type in _ROLE and t.track_type != "band")
    project.mix_settings.master_volume = 0.9 if audible >= 5 else 1.0
    project.mix_settings.limiter = True
    return log_lines


# --- ending ----------------------------------------------------------------

_INTRO_FADE_S = 0.6
_MAX_OUTRO_FADE_S = 6.0


def _section_seconds(project: SongProject, bars: int) -> float:
    from . import timing
    return timing.beats_to_seconds(project, bars * project.beats_per_bar)


def apply_ending(project: SongProject) -> list[str]:
    """Fade the first section in and the last section out so the song
    resolves instead of stopping mid-bar. Idempotent (recomputes the fades
    from the current sections). Returns log lines."""
    if not project.sections:
        return []
    sections = sorted(project.sections, key=lambda s: s.start_bar)
    first, last = sections[0], sections[-1]
    lines: list[str] = []

    # intro: a short fade-in on whatever plays in the first section
    for t in project.tracks:
        for c in t.clips:
            if c.section_id == first.id:
                c.fade_in_seconds = max(c.fade_in_seconds or 0.0, _INTRO_FADE_S)

    # outro: fade the final section out over most of its length so the last
    # chord/hit rings down rather than cutting
    outro_s = _section_seconds(project, last.length_bars)
    fade = min(outro_s * 0.7, _MAX_OUTRO_FADE_S)
    if fade < 0.5 and len(sections) >= 2:
        # a very short outro can't hold a musical fade — extend it to 4 bars
        last.length_bars = max(last.length_bars, 4)
        outro_s = _section_seconds(project, last.length_bars)
        fade = min(outro_s * 0.7, _MAX_OUTRO_FADE_S)
    faded = 0
    for t in project.tracks:
        for c in t.clips:
            if c.section_id == last.id:
                c.fade_out_seconds = max(c.fade_out_seconds or 0.0, fade)
                faded += 1
    if faded:
        lines.append(f"ending: {fade:.1f}s fade-out over {last.name!r}, "
                     f"{_INTRO_FADE_S:g}s fade-in on {first.name!r}")
    return lines


def finalize_song(project: SongProject) -> list[str]:
    """The full deterministic polish pass: mix + ending."""
    return apply_default_mix(project) + apply_ending(project)
