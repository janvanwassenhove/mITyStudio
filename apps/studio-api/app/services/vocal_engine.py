"""Vocal tracks: which voice sings, when to sing again, and the finished stem.

There is one singing engine (services/singer). A vocal track is sung by
  - the voice profile chosen on the track (someone's consented recordings),
  - or one of the two demo voices, which belong to nobody.
Without the singing voice installed nothing is sung: a stem that exists is
kept, and the result says what to install. Earlier versions fell back on
engines that produced sounds instead of words; nobody wanted those.

Recorded takes (sample clips on a vocal track) are mixed in, and carry the
track's voice when one was chosen on purpose.
"""
from __future__ import annotations

import hashlib
import json
import logging
import re
from dataclasses import dataclass
from pathlib import Path

import numpy as np

from ..config import get_config
from ..models.song import SongProject, StemRef, Track
from . import lyric_text, singer, timing
from .audio_io import read_audio, resample_linear, to_stereo, write_wav
from .singer.engine import SingerStopped
from .render.soundfont_renderer import (SAMPLE_RATE, _register_stem_asset,
                                        track_fingerprint)

log = logging.getLogger(__name__)

# Part of a stem's fingerprint: bump it and every vocal is sung again.
# 7 = one neural singing engine (services/singer) replaced all earlier ones.
VOCAL_ENGINE_VERSION = "7"


@dataclass
class Voice:
    """Who sings a track."""
    name: str
    profile: object | None = None      # VoiceProfile
    demo: str = ""                     # "female" | "male"
    chosen: bool = False               # picked on the track, not a default

    def reference(self) -> tuple[Path, str | None]:
        """(recording the model listens to, gender when known)."""
        if self.profile is None:
            from .singer.engine import demo_voice, make_demo_voices
            if not demo_voice(self.demo).exists():
                make_demo_voices()
            return demo_voice(self.demo), self.demo
        if not self.profile.consent_confirmed:
            raise PermissionError(
                "voice profile has no confirmed consent: refusing to sing")
        from .singer.reference import build_reference, recordings_of
        return build_reference(recordings_of(self.profile)), None


def resolve_voice(track: Track) -> Voice:
    """The track's own choice, else the first consented profile, else a demo
    voice, so a new song can be heard before anyone records anything."""
    from . import voice_profiles as vp
    if track.voice_profile_id:
        p = vp.get_profile(track.voice_profile_id)
        if p is not None:
            return Voice(p.name, profile=p, chosen=True)
    if track.demo_voice:
        return Voice(f"demo voice ({track.demo_voice})", demo=track.demo_voice,
                     chosen=True)
    for p in vp.list_profiles():
        if p.consent_confirmed and p.source_recording_ids \
                and p.status != "disabled":
            return Voice(p.name, profile=p)
    return Voice("demo voice (female)", demo="female")


def vocal_fingerprint(project: SongProject, track: Track) -> str:
    """Track state + words + who sings + engine version."""
    v = resolve_voice(track)
    # new recordings change how someone sounds
    who = "+".join([v.profile.id, *v.profile.source_recording_ids]) \
        if v.profile is not None else v.demo
    words = json.dumps([project.lyrics.language, [
        [ln.section_id, ln.text, ln.take, ln.pick] for ln in project.lyrics.lines]])
    # 1.10.34 sings quick phrases slowly first; only songs that have them,
    # and so lacked words before, are sung again for it
    from .singer.engine import phrases_of
    from .singer.styles import is_loud
    quick = ":quick" if any(ph.slow > 1 for ph in phrases_of(project, track)) \
        else ""
    if is_loud(track.vocal_style, track.vocal_genre):
        quick += ":loud"                 # and rock is sung at full strength
    return (f"{track_fingerprint(project, track)}:"
            f"{hashlib.sha256(words.encode()).hexdigest()[:12]}:"
            f"{who}:v{VOCAL_ENGINE_VERSION}{quick}")


def sing_again(project: SongProject, line_ids: list[str]) -> list[str]:
    """Ask for another take of these lines. The same words elsewhere (a chorus)
    follow, so that they keep sounding the same. Returns the texts."""
    wanted = {ln.text.strip().lower() for ln in project.lyrics.lines
              if ln.id in set(line_ids) and ln.text.strip()}
    out: dict[str, str] = {}
    for ln in project.lyrics.lines:
        if ln.text.strip().lower() in wanted:
            ln.take, ln.pick = ln.take + 1, 0
            out.setdefault(ln.text.strip().lower(), ln.text.strip())
    return list(out.values())


def _phrase_with(project: SongProject, line_id: str):
    """(track, phrase setup, phrase, first and last note of the line) of the
    first sung track that has this line."""
    from .singer.engine import phrases_of, setup_of
    for track in project.tracks:
        if track.track_type not in ("lead_vocal", "backing_vocal") \
                or not _has_melody(track):
            continue
        for ph in phrases_of(project, track):
            starts = [i for i, n in enumerate(ph.notes) if "line_id" in n]
            for k, i in enumerate(starts):
                if ph.notes[i]["line_id"] == line_id:
                    last = starts[k + 1] if k + 1 < len(starts) \
                        else len(ph.notes)
                    ref, gender = resolve_voice(track).reference()
                    return (setup_of(project, track, ref, gender), ph,
                            ph.notes[i], ph.notes[last - 1])
    return None


def line_versions(project: SongProject, line_id: str) -> list[dict]:
    """Every singing of this line that is kept on disk. The worker sings each
    phrase several times; the ones that lost may still please more."""
    from .singer.engine import LEAD, job_of
    from .singer.takes import version_path
    line = next((ln for ln in project.lyrics.lines if ln.id == line_id), None)
    if line is None:
        raise KeyError(line_id)
    found = _phrase_with(project, line_id)
    if found is None:
        return []
    setup, ph, first, last = found
    out: list[dict] = []
    take = missing = 0
    while missing < 3:                  # an undone take may leave a gap
        best = Path(job_of(project, ph, take, setup)["out"])
        missing = 0 if best.exists() else missing + 1
        for pick in range(9):
            path = version_path(best, pick)
            if path.exists():
                out.append({
                    "take": take, "pick": pick, "path": path,
                    "start": first["start"] - ph.start + LEAD - 0.2,
                    "end": last["end"] - ph.start + LEAD + 0.35,
                    "current": (take, pick) == (line.take, line.pick)})
        take += 1
    return out


def choose_version(project: SongProject, line_id: str, take: int,
                   pick: int) -> None:
    """Use this singing of the line, wherever the same words return."""
    if not any((v["take"], v["pick"]) == (take, pick)
               for v in line_versions(project, line_id)):
        raise KeyError(f"{take}.{pick}")
    text = next(ln.text for ln in project.lyrics.lines if ln.id == line_id)
    for ln in project.lyrics.lines:
        if ln.text.strip().lower() == text.strip().lower():
            ln.take, ln.pick = take, pick


def _has_takes(track: Track) -> bool:
    return any(c.clip_type == "sample" for c in track.clips)


def _has_melody(track: Track) -> bool:
    return any(c.clip_type != "sample" and c.note_events for c in track.clips)


def _stem_of(project: SongProject, track: Track) -> StemRef | None:
    return next((s for s in project.stems if s.track_id == track.id
                 and s.stem_type == "vocal"), None)


def needs_render(project: SongProject, track: Track) -> bool:
    stem = _stem_of(project, track)
    exists = stem is not None and (get_config().root / stem.path).exists()
    if exists and stem.source_fingerprint == vocal_fingerprint(project, track):
        return False
    if _has_melody(track) and not singer.available():
        # nothing here can sing: keep what there is; only a track without any
        # stem still gets its recorded takes
        return not exists and _has_takes(track)
    return _has_melody(track) or _has_takes(track)


def _word_syllable_counts(line: str) -> list[tuple[str, int]]:
    out = []
    for word in line.split():
        clean = re.sub(r"[^A-Za-zÀ-ÖØ-öø-ÿŒœ']", "", word)
        out.append((word, lyric_text.syllable_count(clean) if clean else 1))
    return out


def build_lyrics_alignment(project: SongProject, track: Track) -> list[dict]:
    """Derive line/word timing from the vocal melody notes.

    Notes carry one syllable each (set by generate_melody); words consume as
    many notes as they have syllables. Lines without matching notes fall back
    to an even spread across their section."""
    alignment: list[dict] = []
    # collect vocal notes with absolute times, ordered
    notes: list[dict] = []
    for clip in track.clips:
        if clip.clip_type == "sample":
            continue
        for n in clip.note_events:
            start = timing.beats_to_seconds(project, clip.start_beat + n.start_beat)
            end = start + timing.beats_to_seconds(project, n.duration_beats)
            notes.append({"id": n.id, "start": start, "end": end,
                          "section_id": clip.section_id,
                          "syllable": n.lyric_syllable.strip(" -")})
    notes.sort(key=lambda x: x["start"])

    note_i = 0
    for line in project.lyrics.lines:
        words_spec = _word_syllable_counts(line.text)
        if not words_spec:
            continue
        section = project.get_section(line.section_id) if line.section_id else None
        line_notes_available = notes[note_i:]
        if line.section_id:
            line_notes_available = [x for x in line_notes_available
                                    if x["section_id"] in (line.section_id, "")]
        words: list[dict] = []
        if line_notes_available:
            k = 0
            exact = lyric_text.spelled(
                line.text, [x["syllable"] for x in line_notes_available])
            if exact is not None:
                words_spec = [(word, exact.count(i))
                              for i, (word, _) in enumerate(words_spec)]
            for word, syl_count in words_spec:
                if not syl_count:       # a dash by itself is not sung
                    if words:
                        words.append({**words[-1], "word": word})
                    continue
                chunk = line_notes_available[k:k + syl_count]
                if not chunk:
                    break
                words.append({"word": word,
                              "start_time": round(chunk[0]["start"], 4),
                              "end_time": round(chunk[-1]["end"], 4),
                              "linked_note_id": chunk[0]["id"]})
                k += syl_count
            note_i += k
        if len(words) < len(words_spec):
            # fallback: spread remaining words across the section (or 3s)
            if section is not None:
                sec_t = timing.section_timing(project, section.id)
                base = words[-1]["end_time"] if words else sec_t["start_seconds"]
                end = sec_t["end_seconds"]
            else:
                base = words[-1]["end_time"] if words else 0.0
                end = base + 3.0
            remaining = words_spec[len(words):]
            step = max((end - base) / max(len(remaining), 1), 0.15)
            for j, (word, _) in enumerate(remaining):
                words.append({"word": word,
                              "start_time": round(base + j * step, 4),
                              "end_time": round(base + (j + 1) * step, 4),
                              "linked_note_id": None})
        confidence = (sum(1 for w in words if w["linked_note_id"]) /
                      max(len(words), 1))
        alignment.append({
            "line_id": line.id,
            "section_id": line.section_id,
            "text": line.text,
            "start_time": words[0]["start_time"],
            "end_time": words[-1]["end_time"],
            "words": words,
            "confidence": round(confidence, 2),
        })
    return alignment


def _mix_recorded_takes(project: SongProject, track: Track, stem_path: Path,
                        voice: Voice, warnings: list[str],
                        render_log: list[str]) -> None:
    """Sing it yourself: recorded takes at their place on the timeline, in the
    track's voice when one was chosen (someone's own singing gives the most
    natural phrasing there is)."""
    clips = [c for c in track.clips if c.clip_type == "sample"]
    if not clips:
        return
    from .render.sample_renderer import _render_clip
    data, _ = read_audio(stem_path)
    data = to_stereo(data).copy()
    convert = voice.chosen and singer.available()
    for clip in clips:
        take = np.zeros_like(data)
        _render_clip(project, clip, take, warnings)
        heard = np.flatnonzero(np.abs(take).max(axis=1) > 1e-4)
        if convert and heard.size:
            a, b = int(heard[0]), int(heard[-1]) + 1
            try:
                from .singer.engine import revoice
                ref, _ = voice.reference()
                sung = revoice(take[a:b].mean(axis=1), ref)
                n = min(len(sung), b - a)
                take[:] = 0
                take[a:a + n] = sung[:n, None]
                render_log.append(f"{track.name}: take sung by {voice.name}")
            except SingerStopped:
                raise
            except Exception as e:  # noqa: BLE001 - the take itself still plays
                warnings.append(f"{track.name}: your take kept its own voice "
                                f"({e})")
        data += take
    peak = float(np.max(np.abs(data)))
    if peak > 1.0:
        data /= peak
    write_wav(stem_path, data, SAMPLE_RATE)
    render_log.append(f"{track.name}: mixed {len(clips)} recorded take(s)")


def render_vocal_stems(project: SongProject) -> dict:
    """Sing every vocal track that changed; stores the stems and the lyric
    timing (lyrics_alignment.json)."""
    from .midi_export import _safe_name
    cfg = get_config()
    results: dict = {"rendered": [], "skipped": [], "errors": [],
                     "warnings": [], "render_log": [], "stopped": False}
    tracks = [t for t in project.tracks
              if t.track_type in ("lead_vocal", "backing_vocal")]
    if not tracks:
        results["skipped"].append("no vocal tracks")
        return results

    for track in tracks:
        if _has_melody(track) and not singer.available():
            why = ("needs the singing voice: install it in the Voices screen"
                   if singer.supported() else
                   "needs the singing voice, which requires an NVIDIA graphics "
                   "card with 8 GB of memory")
            results["warnings"].append(f"{track.name}: {why}")
        if not needs_render(project, track):
            results["skipped"].append(f"{track.name}: nothing to sing again")
            continue
        voice = resolve_voice(track)
        out = cfg.stems_dir / project.id \
            / f"vocal_{_safe_name(track.name)}_{track.id[:8]}.wav"
        out.parent.mkdir(parents=True, exist_ok=True)
        fp = vocal_fingerprint(project, track)
        # sing next to the old stem: a failure must not cost the user that one
        fresh = out.with_name(out.stem + ".new.wav")
        try:
            if _has_melody(track) and singer.available():
                from .singer.engine import sing
                reference, gender = voice.reference()
                lines, warns = sing(project, track, reference, gender, fresh)
                results["render_log"].append(f"{track.name}: {voice.name}")
                results["render_log"].extend(lines)
                results["warnings"].extend(f"{track.name}: {w}" for w in warns)
            else:
                total = max(int(project.duration_seconds() * SAMPLE_RATE),
                            SAMPLE_RATE)
                write_wav(fresh, np.zeros((total, 2), np.float32), SAMPLE_RATE)
            _mix_recorded_takes(project, track, fresh, voice,
                                results["warnings"], results["render_log"])
            from .render.clip_fades import apply_midi_clip_fades
            results["render_log"].extend(
                apply_midi_clip_fades(project, track, fresh))
            fresh.replace(out)
        except SingerStopped:
            fresh.unlink(missing_ok=True)
            results["stopped"] = True
            break
        except Exception as e:  # noqa: BLE001 - one track must not stop the rest
            log.exception("singing %s failed", track.name)
            fresh.unlink(missing_ok=True)
            results["errors"].append(f"{track.name}: {e}")
            continue
        rel = out.relative_to(cfg.root).as_posix()
        project.stems = [s for s in project.stems if not (
            s.track_id == track.id and s.stem_type == "vocal")]
        stem = StemRef(track_id=track.id, stem_type="vocal", path=rel,
                       source_fingerprint=fp)
        _register_stem_asset(stem, track.name, "vocal_stem")
        project.stems.append(stem)
        results["rendered"].append({"track": track.name, "path": rel})

    # lyric timing follows from the melody, whether or not anything was sung
    lead = next((t for t in tracks if t.track_type == "lead_vocal"), tracks[0])
    path = cfg.projects_dir / project.id / "lyrics_alignment.json"
    path.parent.mkdir(parents=True, exist_ok=True)
    path.write_text(json.dumps(build_lyrics_alignment(project, lead), indent=1),
                    encoding="utf-8")

    from .render.waveforms import update_waveform_cache
    update_waveform_cache(project)
    return results
