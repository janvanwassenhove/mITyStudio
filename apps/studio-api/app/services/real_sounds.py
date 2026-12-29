"""Which sounds in the library are the best recordings of a real instrument.

One complete bank has something for every part, but it spends little on each
instrument. A file with only a guitar can hold every string and every strength
of playing. Such a file takes the place of the same instrument from a complete
bank, when it is clearly the richer recording and after it has played for us:
downloaded files are often an octave off, out of tune or half empty.
"""
from __future__ import annotations

import json
import logging
import math
import re
import struct
import subprocess
import tempfile
from dataclasses import dataclass
from functools import lru_cache
from pathlib import Path

import numpy as np

from ..db import get_db
from ..models.song import Track

log = logging.getLogger(__name__)

COMPLETE = 100             # presets: a bank with every instrument in it


@dataclass(frozen=True)
class Kind:
    programs: tuple[int, ...]      # General MIDI numbers of this instrument
    names: str                     # how files and presets call it
    never: str
    plays: tuple[int, ...]         # the notes it must be able to play


KINDS = {
    "kit": Kind((0, 8), r"standard|studio|acoustic|room|drum ?kit",
                r"808|909|elec|synth|techno|house|hip|jazz|brush|orch|power",
                (36, 38, 42, 45, 46, 49, 51)),
    "piano": Kind((0, 1), r"grand|piano",
                  r"elec|e\.?piano|\bep\b|pad|toy|honky|live|rev\b|space|vib",
                  (36, 48, 60, 72)),
    "epiano": Kind((4,), r"rhodes|wurl|suitcase|tine", r"pad|drum",
                   (40, 48, 60, 72)),
    "nylon": Kind((24,), r"nylon|classical g|spanish|flamenco", r"bass",
                  (43, 50, 57, 64, 71)),
    "steel": Kind((25,), r"acoustic guit|steel (string )?g|folk guit",
                  r"bass|drum|elec|12.?str", (43, 50, 57, 64, 71)),
    "electric": Kind((26, 27), r"les paul|strat|telecaster|electric guit"
                     r"|clean guit|hollow", r"bass|dist|overdr|metal|crunch"
                     r"|acoust|piano|mute", (43, 50, 57, 64, 71)),
    "drive": Kind((29, 30), r"overdr|distort.*guit|crunch", r"bass|pad",
                  (43, 50, 57, 64)),
    "upright": Kind((32,), r"aco\w* ?bass|upright|double bass", r"guit|drum",
                    (31, 36, 41, 48)),
    "ebass": Kind((33, 34), r"finger.*bass|fender ?(jazz|prec|bass)|p-?bass"
                  r"|precision|jazz ?bass|elec\w* bass|bass guitar",
                  r"synth|drum|acou|slap|fretl", (31, 36, 41, 48)),
    "strings": Kind((48, 49), r"string ?(ens|sec|orch)|strings",
                    r"guit|synth|trem|pizz|bass|cell|viol|pad", (48, 55, 62, 69, 76)),
    "brass": Kind((61,), r"brass ?sec|brass ens", r"synth", (50, 57, 62, 69)),
    "organ": Kind((16, 17, 18), r"hammond|drawbar|b-?3\b|rock organ",
                  r"church|pipe|bass", (48, 60, 72)),
}
_RICHER = 1.0                  # this much more than the bank has: see _depth
_MUCH_RICHER = 3.0
_LISTEN = 3                    # files that may play for a part


def _tables(path: Path) -> dict[str, bytes]:
    """The part of a SoundFont that says which recording is under which key."""
    with open(path, "rb") as f:
        f.seek(12)
        while len(head := f.read(8)) == 8:
            cid, size = struct.unpack("<4sI", head)
            if cid == b"LIST" and f.read(4) == b"pdta":
                raw, at, out = f.read(size - 4), 0, {}
                while at + 8 <= len(raw):
                    name, n = struct.unpack_from("<4sI", raw, at)
                    out[name.decode("latin-1")] = raw[at + 8:at + 8 + n]
                    at += 8 + n + (n & 1)
                return out
            f.seek(size - (4 if cid == b"LIST" else 0) + (size & 1), 1)
    return {}


def _read(path: Path) -> list[dict]:
    """Every preset with the seconds of recording behind it, how many
    strengths of playing were recorded, and the keys it has."""
    t = _tables(path)

    def rows(name: str, fmt: str) -> list[tuple]:
        size = struct.calcsize(fmt)
        raw = t.get(name, b"")
        return list(struct.iter_unpack(fmt, raw[:len(raw) // size * size]))
    presets, pbag, pgen = rows("phdr", "<20sHHHIII"), rows("pbag", "<HH"), \
        rows("pgen", "<HH")
    insts, ibag, igen = rows("inst", "<20sH"), rows("ibag", "<HH"), \
        rows("igen", "<HH")
    samples = rows("shdr", "<20sIIIIIBbHH")
    packed = 3.5 if path.suffix.lower() == ".sf3" else 1   # bytes, compressed
    out = []
    for p, after in zip(presets, presets[1:]):
        zones = []
        for b in range(p[3], after[3]):
            inst = dict(pgen[pbag[b][0]:pbag[b + 1][0]]).get(41)
            if inst is None:
                continue
            for z in range(insts[inst][1], insts[inst + 1][1]):
                g = dict(igen[ibag[z][0]:ibag[z + 1][0]])
                if 53 in g:
                    zones.append((g[53], g.get(43, 0x7F00), g.get(44, 0x7F00)))
        used = {z[0] for z in zones}
        out.append({
            "name": p[0].split(b"\0")[0].decode("latin-1").strip(),
            "program": p[1], "bank": p[2],
            "seconds": round(sum((samples[i][2] - samples[i][1]) * packed
                                 / max(samples[i][5], 1) for i in used), 1),
            "strengths": max((len({v for _, k, v in zones
                                   if (k & 255) <= key <= (k >> 8)})
                              for key in (36, 40, 48, 60)), default=0),
            "keys": sorted({(k & 255, k >> 8) for _, k, _ in zones})})
    return out


def _kept(key: str, make) -> object:
    """Worked out once per file and kept in the database."""
    db = get_db()
    row = db.execute("SELECT value FROM settings WHERE key=?", (key,)).fetchone()
    if row:
        return json.loads(row["value"])
    value = make()
    db.execute("INSERT INTO settings (key, value) VALUES (?, ?) ON CONFLICT(key)"
               " DO UPDATE SET value=excluded.value", (key, json.dumps(value)))
    db.commit()
    return value


def _presets(asset) -> list[dict]:
    try:
        return _kept(f"sf2_depth1:{asset.id}:{asset.file_size}",
                     lambda: _read(Path(asset.original_path)))
    except (OSError, struct.error, IndexError, ValueError) as e:
        log.warning("cannot look into %s: %s", asset.filename, e)
        return []


def _depth(p: dict) -> float:
    return math.log2(max(p["seconds"], 0.1)) + min(p["strengths"], 8) / 2


def _has(p: dict, notes) -> bool:
    return all(any(lo <= n <= hi for lo, hi in p["keys"]) for n in notes)


def _called(kind: Kind, words: str) -> bool:
    return bool(re.search(kind.names, words, re.I)) \
        and not re.search(kind.never, words, re.I)


def deeper(asset, preset: dict, notes=()) -> tuple[object, dict] | None:
    """A richer recording of the instrument that `preset` is, if the library
    has one that can play these notes and plays them well. A sound from a file
    of its own was perhaps chosen with care: only a much richer one will do."""
    from . import asset_repo
    from .capabilities import fluidsynth_path
    drums = preset["bank"] == 128
    mine = _presets(asset)
    now = next((p for p in mine if (p["bank"], p["program"])
                == (preset["bank"], preset["program"])), None)
    if now is None or fluidsynth_path() is None:
        return None
    complete = len(mine) >= COMPLETE
    if complete:
        kind = next((k for n, k in KINDS.items() if (n == "kit") == drums
                     and preset["program"] in k.programs), None) \
            if preset["bank"] in (0, 128) else None
    else:
        kind = KINDS.get(_kind_named(f"{now['name']} {asset.filename}"))
    if kind is None or (kind is KINDS["kit"]) != drums:
        return None
    enough = _depth(now) + (_RICHER if complete else _MUCH_RICHER)
    found: dict[tuple, tuple[float, object, dict]] = {}
    for a in asset_repo.list_assets("soundfont", include_missing=False):
        if a.id == asset.id or a.extension not in (".sf2", ".sf3"):
            continue
        presets = _presets(a)
        if len(presets) >= COMPLETE:
            continue
        for p in presets:
            # in a small file the name of the file says as much
            if (p["bank"] == 128) == drums and _called(
                    kind, f"{p['name']} {a.filename}") \
                    and _depth(p) >= enough \
                    and _has(p, {*kind.plays, *notes}):
                same = (p["seconds"], len(p["keys"]))     # a copy of a file
                if same not in found or _depth(p) > found[same][0]:
                    found[same] = (_depth(p), a, p)
    for _, a, p in sorted(found.values(), key=lambda x: -x[0])[:_LISTEN]:
        if plays_well(a, p, kind, drums) and not (
                drums and _uneven(a, p, asset, now, kind)):
            return a, {k: p[k] for k in ("name", "bank", "program")}
    return None


# --- playing for us ----------------------------------------------------------

def _heard(asset, preset: dict, kind: Kind) -> list:
    return _kept(
        f"sf2_heard1:{asset.id}:{asset.file_size}:{preset['bank']}:"
        f"{preset['program']}:{','.join(map(str, kind.plays))}",
        lambda: _listen(asset, preset, kind.plays))


def plays_well(asset, preset: dict, kind: Kind, drums: bool) -> bool:
    return _in_order(_heard(asset, preset, kind), drums)


def _uneven(asset, preset: dict, bank, known: dict, kind: Kind) -> bool:
    """A kit whose hi-hats or toms are far softer or louder than in the kit
    it would replace, both compared to their own snare."""
    here, there = (_heard(a, p, kind) for a, p in ((asset, preset), (bank, known)))
    if not there:
        return False
    snare = kind.plays.index(38)
    return any(abs((a[0] - here[snare][0]) - (b[0] - there[snare][0])) > 9
               for a, b in zip(here, there))


# the meter sometimes takes three vibrations of a high note for one
_THREE = 1902


def _in_order(heard: list[tuple[float, float | None]], drums: bool) -> bool:
    """Every note sounds, none far louder than the others, and in tune. Very
    low notes are too low to measure: those only have to sound."""
    if not heard:
        return False
    db = [level for level, _ in heard]
    if min(db) < -58 or max(db) - min(db) > (30 if drums else 18):
        return False
    if drums:
        return True
    cents = [c for _, c in heard if c is not None]
    return len(cents) >= len(heard) - 1 \
        and all(abs(c) <= 30 or abs(c + _THREE) <= 30 for c in cents)


def _listen(asset, preset: dict, notes) -> list[tuple[float, float | None]]:
    """(loudness in dB, cents away from the note) for each note, played."""
    import mido

    from .audio_io import read_audio, to_stereo
    from .capabilities import fluidsynth_path
    from .render.effects import _pitch_track
    channel = 9 if preset["bank"] == 128 else 0
    mid = mido.MidiFile(ticks_per_beat=480)              # 120 bpm: 1.5 s a note
    line = mido.MidiTrack()
    mid.tracks.append(line)
    if channel == 0:
        line.append(mido.Message("control_change", control=0,
                                 value=preset["bank"] & 127))
    line.append(mido.Message("program_change", program=preset["program"],
                             channel=channel))
    for i, n in enumerate(notes):
        line.append(mido.Message("note_on", note=n, velocity=90, time=480 if i
                                 else 0, channel=channel))
        line.append(mido.Message("note_off", note=n, time=960, channel=channel))
    try:
        with tempfile.TemporaryDirectory() as td:
            mid.save(f"{td}/a.mid")
            subprocess.run(
                [fluidsynth_path(), "-ni", "-g", "0.7", "-r", "44100", "-R",
                 "0", "-C", "0", "-o", "synth.dynamic-sample-loading=1", "-F",
                 f"{td}/a.wav", str(asset.original_path), f"{td}/a.mid"],
                capture_output=True, timeout=60, check=True)
            data, rate = read_audio(Path(td) / "a.wav")
    except (OSError, subprocess.SubprocessError, ValueError) as e:
        log.warning("%s could not play: %s", asset.filename, e)
        return []
    mono, out = to_stereo(data).mean(axis=1), []
    for i, n in enumerate(notes):
        part = mono[int((i * 1.5 + 0.02) * rate):int((i * 1.5 + 0.9) * rate)]
        # the loudest twentieth of a second: a hi-hat is over before you know
        short = part[:len(part) // 2205 * 2205].reshape(-1, 2205)
        level = 20 * math.log10(float(np.sqrt((short ** 2).mean(axis=1).max()))
                                + 1e-9) if len(short) else -180.0
        f0 = _pitch_track(part, rate, 512) if len(part) > rate // 4 \
            and channel == 0 else np.zeros(1)
        f0 = f0[f0 > 0]
        out.append((level, float(100 * (12 * np.log2(np.median(f0) / 440) + 69
                                        - n)) if len(f0) >= 8 else None))
    return out


# --- what a track plays on ---------------------------------------------------

@lru_cache(maxsize=256)
def _kind_named(words: str) -> str:
    return next((n for n, k in KINDS.items() if _called(k, words)), "")


def _own_name(track: Track) -> str:
    """The name of the sound and its file, when that is a file of its own and
    not a complete bank: numbers mean nothing there."""
    from . import asset_repo
    cfg = track.instrument_config
    asset = asset_repo.get_asset(cfg.soundfont_asset_id) \
        if cfg.soundfont_asset_id and not cfg.synth_patch else None
    if asset is None or asset.is_missing:
        return ""
    presets = _presets(asset)
    if not 0 < len(presets) < COMPLETE:
        return ""
    name = next((p["name"] for p in presets
                 if (p["bank"], p["program"]) == (cfg.bank, cfg.program)), "")
    return f"{name} {asset.filename}"


def kind_of(track: Track) -> tuple[str, bool]:
    """(the instrument this track plays on, "" if it has no name here; whether
    it is a file of its own instead of a sound from a complete bank)."""
    cfg = track.instrument_config
    if cfg.synth_patch:
        return _PATCHES.get(cfg.synth_patch, ""), False
    if own := _own_name(track):
        return _kind_named(own), True
    if cfg.is_drum_kit:
        return "kit", False
    return next((n for n, k in KINDS.items() if n != "kit"
                 and cfg.program in k.programs), ""), False


def is_real(track: Track) -> bool:
    """A recorded instrument, not a synthesizer or a sound of one."""
    cfg = track.instrument_config
    if cfg.synth_patch or not cfg.soundfont_asset_id:
        return False
    if own := _own_name(track):
        return not re.search(r"syn|saw|pad|lead|square|moog|juno|poly|wave", own,
                             re.I)
    return not 80 <= cfg.program < 104


# the built-in synth sounds that stand for an instrument
_PATCHES = {"keys_epiano": "epiano", "organ_synth": "organ", "drum_kit": "kit"}
