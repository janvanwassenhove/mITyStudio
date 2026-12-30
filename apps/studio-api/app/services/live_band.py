"""The written parts, played by a band.

MIDI through sampled instruments always sounds a bit like a keyboard. A "band"
track replaces those tracks by one recording: the music model that also sings
(ACE-Step 1.5, on this computer) plays the song again in its own genre, with
the MIDI band as its score, so chords, beat and structure stay as written.

It is an ordinary track: volume, effects, mute, solo and undo work as always.
Mute or remove it and the separate instruments sound again. Its price is that
it is one recording: drums or bass cannot be turned up on their own.
"""
from __future__ import annotations

import hashlib
import json
import logging

import numpy as np

from ..config import get_config
from ..models.song import (INSTRUMENT_TRACK_TYPES, SongProject, StemRef,
                           Track)
from . import singer
from .audio_io import AudioReadError, read_audio, write_wav
from .genres import genre_profile
from .render.effects import limit, loudness
from .render.stem_effects import track_audio

log = logging.getLogger(__name__)

RATE = 44100
BAND_VERSION = "1"        # raise to have every band play again
MAX_SECONDS = 300         # what fits on an 8 GB card
FOLLOW = 1.0              # share of the steps in which the model has the score;
#                           less loses the chords (docs/singing-quality.md)
UNDER_A_VOICE = -17.0     # dB; the lead voice comes out at about -14
KEEP = 4                  # recordings kept per song, for undo

# Genres in which the recording sounds more like the genre than the separate
# instruments do (docs/singing-quality.md). In the others it is there on request.
PLAYS_WELL = {"rock", "pop", "hiphop", "schlager"}

# What a producer would write on the session sheet. {i} = the instruments.
SOUND = {
    "rock": "energetic rock band, {i}, loud real amplifiers, punchy live drum "
            "kit, raw studio recording",
    "pop": "modern pop band, {i}, live acoustic drums, warm polished studio "
           "production",
    "dance": "club track, {i}, pumping kick, deep analog bass, wide synths, "
             "professional mix",
    "synthwave": "1980s synthwave, {i}, analog synthesizers, gated drums, "
                 "nostalgic warm production",
    "jazz": "acoustic jazz combo, {i}, walking upright double bass, brushed "
            "swing drums, intimate live club recording, natural room",
    "bossa": "bossa nova combo, {i}, nylon string guitar, soft brushes and "
             "shaker, warm intimate recording",
    "funk": "tight funk band, {i}, slap bass, clean wah guitar, dry punchy "
            "drums, live studio recording",
    "soul": "classic soul band, {i}, warm electric bass, rhodes, laid-back "
            "live drums, vintage tape recording",
    "reggae": "roots reggae band, {i}, offbeat guitar skank, deep round bass, "
              "one drop drums, vintage analog recording",
    "hiphop": "boom bap hip hop beat, {i}, dusty drum breaks, deep bass, "
              "jazzy rhodes chords, vinyl warmth",
    "country": "country band, {i}, acoustic guitar strumming, pedal steel, "
               "live drums, warm Nashville studio recording",
    "schlager": "Dutch schlager party band, {i}, accordion, oompah bass, "
                "steady live drums, cheerful polished studio production",
    "ballad": "intimate ballad, {i}, soft piano, gentle live drums, warm "
              "natural studio recording",
    "ambient": "cinematic ambient, {i}, evolving textures, soft strings, wide "
               "deep space",
}
_NAMES = {
    "drums": "drums", "bass": "bass", "guitar": "guitar", "keys": "piano",
    "synth": "synthesizer", "strings": "strings", "brass": "brass section",
}
_GUITAR = {"rock": "distorted electric guitars", "country": "acoustic guitar",
           "bossa": "nylon guitar", "jazz": "hollow-body jazz guitar"}
_KEYS = {"soul": "rhodes piano", "funk": "clavinet", "hiphop": "rhodes piano",
         "reggae": "organ", "schlager": "accordion",
         "synthwave": "synthesizer", "jazz": "grand piano",
         "dance": "synthesizer"}


def band_track(project: SongProject) -> Track | None:
    return next((t for t in project.tracks if t.track_type == "band"), None)


def why_not(project: SongProject) -> str:
    """Why no band can play here; "" when it can."""
    if not singer.available():
        return "the band needs the singing voice to be installed " \
               "(Voices screen)"
    if project.duration_seconds() > MAX_SECONDS:
        return "the song is too long for the band (at most " \
               f"{MAX_SECONDS // 60} minutes)"
    return ""


def suits(project: SongProject) -> bool:
    """Is a band what this genre needs, without anyone asking for it?"""
    return genre_profile(project).family in PLAYS_WELL and not why_not(project)


def info(project: SongProject) -> dict:
    """For the assistants (chat and MCP)."""
    return {"can_play": not why_not(project), "suits_genre": suits(project),
            "plays_now": band_track(project) is not None}


def add(project: SongProject, name: str = "") -> Track:
    """The band goes on top: it is what you hear."""
    track = Track(name=name or "Live band", track_type="band")
    project.tracks.insert(0, track)
    return track


def players(project: SongProject) -> list[Track]:
    """The tracks whose parts the band plays; muted ones sit out."""
    return [t for t in project.tracks
            if t.track_type in INSTRUMENT_TRACK_TYPES and not t.mute
            and any(c.note_events for c in t.clips)]


def words_for(project: SongProject, track: Track) -> str:
    family = genre_profile(project).family
    names = dict(_NAMES, guitar=_GUITAR.get(family, "electric guitar"),
                 keys=_KEYS.get(family, "piano"))
    who = ", ".join(dict.fromkeys(names[t.track_type]
                                  for t in players(project)
                                  if t.track_type in names))
    parts = [track.band_words.strip(), project.style.strip()[:80],
             SOUND.get(family, SOUND["pop"]).format(i=who or "band")]
    return ", ".join(x for x in parts if x) + ", instrumental, no vocals"


def fingerprint(project: SongProject, track: Track) -> str:
    """Everything the band has to play again for. Levels and effects of the
    separate instruments are not among them."""
    parts = [[t.track_type, t.instrument_config.model_dump(),
              [[c.start_beat, c.duration_beats, c.fade_in_seconds,
                c.fade_out_seconds, c.gain_db,
                [[n.midi_note, n.start_beat, n.duration_beats, n.velocity]
                 for n in c.note_events]] for c in t.clips]]
             for t in players(project)]
    text = json.dumps([BAND_VERSION, words_for(project, track),
                       track.band_take, project.bpm, project.key,
                       project.time_signature, project.total_bars(), parts])
    return hashlib.sha256(text.encode()).hexdigest()[:24]


def _version(project: SongProject, track: Track) -> str:
    """The performance, and whether it has to leave room for a voice."""
    sung = any(t.track_type == "lead_vocal" for t in project.tracks)
    return fingerprint(project, track) + ("-sung" if sung else "")


def _stem(project: SongProject, track: Track) -> StemRef | None:
    return next((s for s in project.stems if s.track_id == track.id
                 and s.stem_type == "band"), None)


def is_fresh(project: SongProject) -> bool:
    """The recording is there, and it is of the song as it is now."""
    track = band_track(project)
    stem = _stem(project, track) if track else None
    return bool(stem and (get_config().root / stem.path).exists()
                and stem.source_fingerprint == _version(project, track))


def needs_render(project: SongProject) -> bool:
    track = band_track(project)
    return bool(track and not track.mute and players(project)
                and not is_fresh(project) and not why_not(project))


def replaced(project: SongProject) -> set[str]:
    """Tracks that must not sound, because the band plays them. Soloing one
    of them lets you hear the written part."""
    track = band_track(project)
    if track is None:
        return set()
    if not is_fresh(project):
        return {track.id}           # an old recording does not fit the song
    if track.mute or any(t.solo for t in project.tracks):
        return set()
    return {t.id for t in project.tracks
            if t.track_type in INSTRUMENT_TRACK_TYPES}


# How loud each part is in what the band hears, in dB. A part that drowns in
# the example is not played: with a loud bass the cymbals simply disappeared.
_BALANCE = {"drums": 0.0, "bass": -5.0, "fx": -8.0}
_OTHERS = -3.0


def score(project: SongProject) -> tuple[np.ndarray, float, list[str]]:
    """What the band reads: the written parts as audio, each well audible.
    Also how loud these parts are together in the song itself."""
    total = max(int(project.duration_seconds() * RATE), RATE)
    out = np.zeros((total, 2), np.float32)
    mixed = np.zeros((total, 2), np.float32)
    problems = []
    for t in players(project):
        for stem in project.stems:
            if stem.track_id != t.id or stem.stem_type != "instrument":
                continue
            try:
                data, _ = track_audio(project, t, stem)
            except (AudioReadError, OSError) as e:
                problems.append(f"{t.name}: {e}")
                continue
            n = min(len(data), total)
            mixed[:n] += data[:n]
            own = loudness(data[:n], RATE)
            if own > -69:
                out[:n] += data[:n] * 10 ** (
                    (_BALANCE.get(t.track_type, _OTHERS) - 20 - own) / 20)
    return out, loudness(mixed, RATE), problems


# A finished mix has about this much sound per band, in dB of the whole.
_TONE_HZ = (0, 120, 500, 2000, 6000, 20000)
_TONE_DB = (-5.0, -3.5, -8.0, -14.0, -19.0)
_TONE_MAX = 9.0


def open_up(data: np.ndarray) -> np.ndarray:
    """The model sometimes plays under a blanket. Bring the bands that are
    far off towards a normal balance, gently and never by more than 9 dB."""
    n = len(data)
    if n < RATE:
        return data
    size = 4096
    mono = data.mean(1)[:n // size * size].reshape(-1, size)
    power = (np.abs(np.fft.rfft(mono * np.hanning(size))) ** 2).sum(0)
    freqs = np.fft.rfftfreq(size, 1 / RATE)
    share = np.array([power[(freqs >= a) & (freqs < b)].sum()
                      for a, b in zip(_TONE_HZ, _TONE_HZ[1:])])
    share = 10 * np.log10(share / max(share.sum(), 1e-12) + 1e-9)
    off = np.array(_TONE_DB) - share
    gain = np.clip(np.sign(off) * np.maximum(np.abs(off) - 3, 0),
                   -_TONE_MAX, _TONE_MAX)       # 3 dB off is taste
    curve = 10 ** (np.interp(
        np.log2(np.maximum(np.fft.rfftfreq(n, 1 / RATE), 20)),
        np.log2([70, 250, 1000, 3500, 9000]), gain) / 20)
    return np.stack([np.fft.irfft(np.fft.rfft(data[:, ch]) * curve, n)
                     for ch in range(data.shape[1])], 1).astype(np.float32)




def _fade(project: SongProject, data: np.ndarray) -> np.ndarray:
    """The song starts and ends as written: the fades that all parts of the
    first and the last bars have in common."""
    end = project.duration_beats()
    clips = [c for t in players(project) for c in t.clips if c.note_events]
    first = [c.fade_in_seconds for c in clips if c.start_beat < 0.01]
    last = [c.fade_out_seconds for c in clips
            if c.start_beat + c.duration_beats > end - 0.01]
    for seconds, at_end in ((min(first, default=0), False),
                            (min(last, default=0), True)):
        n = min(int(seconds * RATE), len(data))
        if n > 0:
            ramp = np.linspace(0, 1, n, dtype=np.float32)[:, None]
            if at_end:
                data[-n:] *= ramp[::-1]
            else:
                data[:n] *= ramp
    return data


def render(project: SongProject) -> dict:
    """Let the band play when the song changed. The instrument stems must be
    up to date."""
    from .midi_export import _safe_name
    from .render.soundfont_renderer import _register_stem_asset
    from .render.waveforms import update_waveform_cache
    from .singer.engine import SingerStopped, run_worker

    result: dict = {"warnings": [], "errors": [], "stopped": False,
                    "rendered": False}
    track = band_track(project)
    if track is None or track.mute:
        return result
    if not players(project) or is_fresh(project):
        return result
    problem = why_not(project)
    if problem:
        result["warnings"].append(f"{track.name}: {problem}; the separate "
                                  "instruments play")
        return result

    cfg = get_config()
    key = fingerprint(project, track)
    folder = cfg.analysis_cache_dir / "band"
    folder.mkdir(parents=True, exist_ok=True)
    kept = folder / f"{_safe_name(project.id)}_{key}.wav"
    if not kept.exists():
        written, _, problems = score(project)
        result["warnings"].extend(problems)
        peak = float(np.abs(written).max())
        if peak < 1e-4:
            result["errors"].append(f"{track.name}: the instruments are "
                                    "silent, so there is nothing to play")
            return result
        guide = folder / f"{key}.score.wav"
        fresh = folder / f"{key}.new.wav"
        try:
            write_wav(guide, written / peak * 0.9, RATE)
            run_worker([{
                "band": str(guide), "words": words_for(project, track),
                "bpm": project.bpm, "key": project.key,
                "beats": project.time_signature.split("/")[0],
                "follow": FOLLOW, "name": project.title,
                "seconds": round(len(written) / RATE),
                "seed": 3 + track.band_take, "out": str(fresh)}])
            data, _ = read_audio(fresh)
            data = open_up(data)
            data *= 0.95 / max(float(np.abs(data).max()), 1e-6)
            write_wav(kept, data, RATE)
        except SingerStopped:
            result["stopped"] = True
            return result
        except Exception as e:  # noqa: BLE001 - the instruments still play
            log.exception("the band failed")
            result["errors"].append(f"{track.name}: {e}")
            return result
        finally:
            guide.unlink(missing_ok=True)
            fresh.unlink(missing_ok=True)
    kept.touch()
    _forget(folder, _safe_name(project.id))

    out = cfg.stems_dir / project.id / f"band_{track.id[:8]}.wav"
    out.parent.mkdir(parents=True, exist_ok=True)
    data, _ = read_audio(kept)
    # as loud as the parts it replaces, but never over the words
    level = score(project)[1]
    if any(t.track_type == "lead_vocal" for t in project.tracks):
        level = min(level, UNDER_A_VOICE)
    data = data * 10 ** ((level - loudness(data, RATE)) / 20)
    if float(np.abs(data).max()) > 1.0:
        data = limit(data, RATE, 0.98)
    part = out.with_suffix(".part.wav")
    write_wav(part, _fade(project, data), RATE)
    part.replace(out)
    stem = StemRef(track_id=track.id, stem_type="band",
                   path=out.relative_to(cfg.root).as_posix(),
                   source_fingerprint=_version(project, track))
    project.stems = [s for s in project.stems if s.stem_type != "band"]
    _register_stem_asset(stem, track.name, "rendered_stem")
    project.stems.append(stem)
    update_waveform_cache(project)
    result["rendered"] = True
    return result


def _forget(folder, owner: str) -> None:
    files = sorted(folder.glob(f"{owner}_*.wav"),
                   key=lambda p: p.stat().st_mtime, reverse=True)
    for old in files[KEEP:]:
        try:
            old.unlink()
        except OSError:
            pass
