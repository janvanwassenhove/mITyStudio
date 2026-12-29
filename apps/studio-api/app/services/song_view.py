"""The song as an AI gets to see it.

One description for everyone who edits a song: the chat in the app and AI apps
connected through the MCP server. What is missing here, an AI cannot know.
"""
from __future__ import annotations

from pathlib import Path

from ..models.song import EffectChain, SongProject, Track
from . import asset_repo, voice_profiles

_NAMES = ("C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B")


def _note(midi: int) -> str:
    return f"{_NAMES[midi % 12]}{midi // 12 - 1}"


def _effects(chain: EffectChain) -> list[dict]:
    return [{"id": e.id, "effect_type": e.effect_type,
             **({} if e.enabled else {"enabled": False}),
             "params": {k: round(v, 3) for k, v in e.params.items()}}
            for e in chain.effects]


def _sound(track: Track) -> str:
    """The instrument in words, for example "MuseScore: Picked Bass"."""
    from .render import synth_engine
    from .sf2_parser import get_preset_inventory
    c = track.instrument_config
    if c.synth_patch:
        patch = synth_engine.get_patch(c.synth_patch)
        return f"built-in synth: {patch.label if patch else c.synth_patch}"
    asset = asset_repo.get_asset(c.soundfont_asset_id) \
        if c.soundfont_asset_id else None
    if asset is None:
        return "chosen by the studio"
    try:
        presets = (get_preset_inventory(
            asset.id, Path(asset.original_path)) or {}).get("presets", [])
    except OSError:
        presets = []
    name = next((p["name"] for p in presets if p["bank"] == c.bank
                 and p["program"] == c.program), f"program {c.program}")
    return f"{asset.filename}: {name}"


def _clip(clip, sections: dict[str, str]) -> dict:
    out = {"section": sections.get(clip.section_id, ""),
           "clip_type": clip.clip_type, "start_beat": clip.start_beat,
           "duration_beats": clip.duration_beats}
    if clip.note_events:
        pitches = [n.midi_note for n in clip.note_events]
        out["notes"] = len(pitches)
        out["range"] = f"{_note(min(pitches))}-{_note(max(pitches))}"
    if clip.source_asset_id:
        asset = asset_repo.get_asset(clip.source_asset_id)
        out["sample"] = asset.filename if asset else "(missing file)"
        out["sample_asset_id"] = clip.source_asset_id
        if clip.loop:
            out["loop"] = True
    for k in ("gain_db", "fade_in_seconds", "fade_out_seconds"):
        if getattr(clip, k):
            out[k] = getattr(clip, k)
    return out


def _track(track: Track, sections: dict[str, str],
           singers: dict[str, str]) -> dict:
    out = {"id": track.id, "name": track.name, "track_type": track.track_type,
           "volume": round(track.volume, 3), "pan": round(track.pan, 3),
           "mute": track.mute, "solo": track.solo}
    if track.track_type in ("lead_vocal", "backing_vocal"):
        out["sung_by"] = singers.get(track.voice_profile_id or "") \
            or (f"demo voice ({track.demo_voice})" if track.demo_voice
                else "nobody chosen")
        out["voice_profile_id"] = track.voice_profile_id
        out["demo_voice"] = track.demo_voice
        for k in ("vocal_style", "vocal_genre", "vocal_sound"):
            if getattr(track, k):
                out[k] = getattr(track, k)
        out["autotune"] = track.vocal_tune
    elif track.track_type not in ("sample", "band"):
        out["sound"] = _sound(track)
        out["instrument"] = track.instrument_config.model_dump()
        if track.double:
            out["double"] = True
        if track.made_by == "bed":
            out["made_by"] = "studio: warm layer, follows the chords by itself"
    out["effects"] = _effects(track.effects)
    out["clips"] = [_clip(c, sections) for c in track.clips]
    return out


def overview(project: SongProject) -> dict:
    """Everything about the song except the single notes (see `notes`)."""
    names = {s.id: s.name for s in project.sections}
    singers = {p.id: p.name for p in voice_profiles.list_profiles()}
    mix = project.mix_settings
    return {
        "title": project.title, "style": project.style, "bpm": project.bpm,
        "key": project.key, "time_signature": project.time_signature,
        "duration_seconds": round(project.duration_seconds(), 1),
        "sections": [{
            "id": s.id, "name": s.name, "start_bar": s.start_bar,
            "length_bars": s.length_bars, "energy": s.energy,
            **({"description": s.description} if s.description else {}),
            **({"chords": [[c.symbol, c.beat] for c in s.chords]}
               if s.chords else {})} for s in project.sections],
        "tracks": [_track(t, names, singers) for t in project.tracks],
        "lyrics_language": project.lyrics.language,
        "lyrics": [{"section": names.get(line.section_id, ""),
                    "text": line.text} for line in project.lyrics.lines],
        "mix": {"master_volume": mix.master_volume,
                "normalize": mix.normalize, "limiter": mix.limiter,
                "feel": mix.feel or "written", "glue": mix.glue,
                "made_fuller": mix.fuller > 0,
                "master_effects": _effects(mix.master_effects)},
    }


def find_track(project: SongProject, track: str) -> Track | None:
    return next((t for t in project.tracks if t.id == track
                 or t.name.lower() == track.strip().lower()), None)


def notes(track: Track) -> dict:
    """Every note of a track. Beats count from the start of each clip."""
    return {"track": track.name, "clips": [
        {"section_id": c.section_id, "start_beat": c.start_beat,
         "duration_beats": c.duration_beats,
         "notes": [{"midi_note": n.midi_note, "start_beat": n.start_beat,
                    "duration_beats": n.duration_beats,
                    "velocity": n.velocity} for n in c.note_events]}
        for c in track.clips]}
