"""Make a song sound fuller and more like people playing it.

Everything that is needed for that in one step, so that nobody has to know
which knobs to turn: recorded sounds instead of computer ones, played instead
of typed in, a second take left and right, a warm layer under the choruses,
levels that are measured, and one room and one master for the whole band.

New songs get it by themselves; the studio offers it for older ones. It says
what it did, in terms the interface can translate, and one undo takes it back.
"""
from __future__ import annotations

import re
from pathlib import Path

from ..models.song import (Clip, InstrumentConfig, NoteEvent, Section,
                           SongProject, Track)
from . import mixing, real_sounds, transitions
from .genres import genre_profile

VERSION = 2                 # the same in stores/fuller.ts
_ELECTRONIC = {"dance", "synthwave"}
_SYNTHETIC_WORDS = re.compile(
    r"chip ?tune|8[- ]?bit|16[- ]?bit|electro|synth|techno|\b808\b", re.I)
_RECORDED = {"drums", "bass", "guitar", "keys", "strings", "brass"}
# acoustic music where a doubled part would sound like a mistake
_NOT_DOUBLED = {"jazz", "bossa", "ambient"}
_NO_BED = {"jazz", "bossa", "funk", "reggae", "hiphop"}
_MOST_PARTS = 7
_FEEL = {"dance": "tight", "synthwave": "tight", "jazz": "loose",
         "bossa": "loose", "soul": "loose"}
BED = "Warm layer"


def synthetic(project: SongProject) -> bool:
    """Computer sounds are the point of this music."""
    return genre_profile(project).family in _ELECTRONIC \
        or bool(_SYNTHETIC_WORDS.search(f"{project.style} {project.genre}"))


def from_score(project: SongProject) -> bool:
    """Sheet music says which notes there are: none are added to it."""
    from . import asset_repo
    return any((a := asset_repo.get_asset(i)) is not None
               and a.asset_type == "score" for i in project.source_assets)


def make_fuller(project: SongProject) -> list[dict]:
    """Returns what was done: [{"what": ..., names of tracks and sounds}]."""
    exact = from_score(project)
    done = _recorded_sounds(project)
    if not exact and transitions.apply_transitions(project):
        done.append({"what": "join"})
    names = _double(project)
    if names:
        done.append({"what": "double", "tracks": ", ".join(names)})
    if not exact and _bed(project):
        done.append({"what": "bed", "track": BED})
    mix = project.mix_settings
    mix.feel = _FEEL.get(genre_profile(project).family, "natural") \
        if not synthetic(project) else "tight"
    done.append({"what": "feel_tight" if mix.feel == "tight" else "feel"})
    if mixing.apply_default_mix(project):
        done.append({"what": "mix"})
    done += _players(project)
    mix.glue = True
    done.append({"what": "glue"})
    last = max(project.sections, key=lambda s: s.start_bar, default=None)
    if last is not None and not any(
            c.fade_out_seconds for t in project.tracks for c in t.clips
            if c.section_id == last.id) and mixing.apply_ending(project):
        done.append({"what": "ending"})
    mix.fuller = VERSION
    return done


_WORDS = {
    "sound": "{track} now plays on {sound}",
    "join": "the sections flow into each other",
    "double": "played twice, left and right: {tracks}",
    "bed": "a warm layer under the choruses (track {track!r})",
    "feel": "played with small human differences, joined notes, pedal and swells",
    "feel_tight": "played tight, with joined notes and swells",
    "mix": "levels measured and balanced, everything in one room",
    "amp": "through a guitar amplifier: {tracks}",
    "rotary": "through the turning loudspeaker of an organ: {tracks}",
    "tremolo": "slowly moving from left to right: {tracks}",
    "wah": "with a wah pedal: {tracks}",
    "punch": "more punch in the drums",
    "kick_room": "makes room for the bass drum: {tracks}",
    "echo_ends": "an echo after the last word of a line",
    "glue": "light compression and warmth on the whole song",
    "ending": "a real ending",
}


def in_words(done: list[dict]) -> str:
    return "; ".join(_WORDS[d["what"]].format(**d) for d in done)


def _players(project: SongProject) -> list[dict]:
    """The effects that belong to an instrument, as put on by the mix."""
    out = []
    for kind in ("amp", "rotary", "tremolo", "wah", "punch", "kick_room",
                 "echo_ends"):
        names = [t.name for t in project.tracks if any(
            e.effect_type == kind and e.enabled and e.params.get(mixing.AUTO)
            for e in t.effects.effects)]
        if names:
            out.append({"what": kind, "tracks": ", ".join(names)})
    return out


# --- sounds ------------------------------------------------------------------

def _recorded_sounds(project: SongProject) -> list[dict]:
    """Recorded instruments from the user's library where the song still has a
    computer sound or a tiny one, and the richest recording of an instrument
    where it has a plain one. A good sound of its own stays."""
    if synthetic(project):
        return []
    from . import asset_repo
    from .capabilities import fluidsynth_path
    from .sf2_parser import (_quality, find_best_soundfont,
                             get_preset_inventory)
    if fluidsynth_path() is None:
        return []
    family = genre_profile(project).family
    done = []

    def quality(asset) -> float:
        inv = get_preset_inventory(asset.id, Path(asset.original_path)) or {}
        return _quality(asset, inv.get("presets", []))

    for t in project.tracks:
        cfg = t.instrument_config
        notes = [n for c in t.clips for n in c.note_events]
        if t.track_type not in _RECORDED | {"synth"} or not notes:
            continue
        now = asset_repo.get_asset(cfg.soundfont_asset_id) \
            if cfg.soundfont_asset_id and not cfg.synth_patch else None
        drums = t.track_type == "drums"
        if t.track_type == "synth":
            if real_sounds.is_real(t):
                continue
            match = find_best_soundfont(_player_for(project, t, notes), family)
        elif now is not None and not now.is_missing and quality(now) >= 1:
            match = real_sounds.deeper(
                now, {"bank": 128 if cfg.is_drum_kit else cfg.bank,
                      "program": cfg.program},
                () if drums else {n.midi_note for n in notes})
        else:
            match = find_best_soundfont(t.track_type, family)
        if match is None or quality(match[0]) < 2 \
                or (now is not None and match[0].id == now.id):
            continue
        asset, preset = match
        t.instrument_config = InstrumentConfig(
            soundfont_asset_id=asset.id, bank=preset["bank"],
            program=preset["program"], is_drum_kit=drums)
        done.append({"what": "sound", "track": t.name,
                     "sound": preset["name"]})
    return done


def _player_for(project: SongProject, track: Track, notes: list) -> str:
    """Who plays a synthesizer part in a band without synthesizers: strings
    for long notes, unless there are strings already; else someone on keys."""
    long = sum(n.duration_beats for n in notes) / len(notes) >= 1.5
    others = any(t.track_type == "strings" and t is not track and not t.made_by
                 for t in project.tracks)
    return "strings" if long and not others else "keys"


# --- a second take -----------------------------------------------------------

def _double(project: SongProject) -> list[str]:
    """The one or two parts that gain most from being played twice. Doubling
    everything only makes it crowded."""
    parts = [t for t in project.tracks if any(c.note_events for c in t.clips)]
    for t in parts:
        t.double = False
    if genre_profile(project).family in _NOT_DOUBLED:
        return []

    def rank(t: Track) -> int:
        cfg = t.instrument_config
        if t.track_type == "keys" and not cfg.synth_patch and (
                cfg.program in (0, 1, 3)
                or real_sounds.kind_of(t)[0] in ("piano", "organ", "epiano")):
            return 9                      # a piano is wide by itself
        return {"guitar": 0, "synth": 1, "keys": 2, "brass": 3}.get(
            t.track_type, 9)
    chosen = sorted((t for t in parts if rank(t) < 9), key=rank)[:2]
    for t in chosen:
        t.double = True
    return [t.name for t in chosen]


# --- a warm layer ------------------------------------------------------------

def _big(project: SongProject) -> list[Section]:
    named = [s for s in project.sections
             if re.search(r"chorus|refrein|refrain|drop|hook", s.name, re.I)
             and not re.search(r"pre", s.name, re.I)]
    return named or [s for s in project.sections if s.energy >= 0.75]


def _harmony(project: SongProject, section: Section
             ) -> list[tuple[float, float, list[int]]]:
    """(beat, length, tones) per half bar, from what the chord instruments
    really play there, so the layer can never play another chord."""
    bpb = project.beats_per_bar
    step = bpb / 2 if bpb >= 4 else bpb
    start = section.start_bar * bpb
    chords = [t for t in project.tracks if t.track_type in
              ("keys", "guitar", "synth", "brass") and t.made_by != "bed"]
    held: list[tuple[float, float, list[int]]] = []
    for i in range(round(section.length_bars * bpb / step)):
        a, b = start + i * step, start + (i + 1) * step
        weight: dict[int, float] = {}
        for t in chords:
            sounding = [(n.midi_note % 12, min(b, c.start_beat + n.start_beat
                                               + n.duration_beats)
                         - max(a, c.start_beat + n.start_beat))
                        for c in t.clips for n in c.note_events]
            sounding = [(pc, d) for pc, d in sounding if d > 0]
            if len({pc for pc, _ in sounding}) < 3 \
                    and t.track_type != "guitar":
                continue                  # a melody is no chord
            for pc, d in sounding:
                weight[pc] = weight.get(pc, 0) + d
        if len(weight) < 2:
            continue
        most = max(weight.values())
        tones = sorted(sorted((pc for pc in weight if weight[pc] > most * 0.3),
                              key=lambda pc: -weight[pc])[:3])
        if held and held[-1][2] == tones \
                and abs(held[-1][0] + held[-1][1] - (a - start)) < 1e-6:
            held[-1] = (held[-1][0], held[-1][1] + step, tones)
        else:
            held.append((a - start, step, tones))
    return held


def _bed(project: SongProject) -> bool:
    ours = next((t for t in project.tracks if t.made_by == "bed"), None)
    others = [t for t in project.tracks if t is not ours
              and t.track_type not in ("sample", "band", "fx")
              and any(c.note_events for c in t.clips)]
    family = genre_profile(project).family
    if family in _NO_BED or len(others) >= _MOST_PARTS \
            or any(t.track_type == "strings" for t in others):
        if ours:
            project.tracks.remove(ours)
        return False
    clips = _bed_clips(project)
    if not clips:
        if ours:
            project.tracks.remove(ours)
        return False
    if ours is None:
        ours = Track(name=BED, track_type="strings", made_by="bed")
        _bed_sound(project, ours)
        project.tracks.append(ours)
    ours.clips = clips
    return True


def _bed_sound(project: SongProject, track: Track) -> None:
    from .capabilities import fluidsynth_path
    from .sf2_parser import find_best_soundfont
    match = None
    if fluidsynth_path() is not None and not synthetic(project):
        match = find_best_soundfont("strings", genre_profile(project).family)
    if match:
        track.instrument_config = InstrumentConfig(
            soundfont_asset_id=match[0].id, bank=match[1]["bank"],
            program=match[1]["program"])
    else:
        from .render.synth_engine import default_patch
        track.instrument_config = InstrumentConfig(
            synth_patch=default_patch("strings"))


def _bed_clips(project: SongProject) -> list[Clip]:
    from .music_gen import _voice_chord
    clips, before = [], None
    for s in sorted(_big(project), key=lambda s: s.start_bar):
        notes = []
        for beat, length, tones in _harmony(project, s):
            before = _voice_chord(tones, before, center=64)
            notes += [NoteEvent(midi_note=n, start_beat=beat,
                                duration_beats=length, velocity=74)
                      for n in before]
        if notes:
            clips.append(Clip(section_id=s.id, clip_type="midi",
                              start_beat=s.start_bar * project.beats_per_bar,
                              duration_beats=s.length_bars
                              * project.beats_per_bar, note_events=notes))
    return clips


def follow_changes(project: SongProject) -> None:
    """The chords were changed: the layer under them changes along."""
    ours = next((t for t in project.tracks if t.made_by == "bed"), None)
    if ours is None:
        return
    fades = {c.section_id: (c.fade_in_seconds, c.fade_out_seconds)
             for c in ours.clips}
    clips = _bed_clips(project)
    for c in clips:
        c.fade_in_seconds, c.fade_out_seconds = fades.get(c.section_id, (0, 0))
    if [(c.section_id, [(n.midi_note, n.start_beat, n.duration_beats)
                        for n in c.note_events]) for c in clips] \
            != [(c.section_id, [(n.midi_note, n.start_beat, n.duration_beats)
                                for n in c.note_events]) for c in ours.clips]:
        ours.clips = clips
