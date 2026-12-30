"""Minimal SoundFont2 parser: reads the RIFF INFO name and the preset
headers (pdta→phdr) without loading sample data. Pure stdlib.

Used to inventory the preset names/banks/programs of every .sf2 in the
library so tracks can be matched to a SoundFont that actually contains a
suitable instrument (e.g. a bass preset for a bass track, bank 128 for drums).
"""
from __future__ import annotations

import json
import math
import logging
import struct
from pathlib import Path

from ..db import get_db

log = logging.getLogger(__name__)


class Sf2ParseError(Exception):
    pass


def _read_chunk_header(f) -> tuple[bytes, int]:
    hdr = f.read(8)
    if len(hdr) < 8:
        raise Sf2ParseError("unexpected end of file")
    cid, size = struct.unpack("<4sI", hdr)
    return cid, size


# INFO sub-chunks worth surfacing (SoundFont spec §5): they often carry the
# only provenance a downloaded .sf2 has — author, copyright, comments
_INFO_FIELDS = {b"INAM": "name", b"IENG": "author", b"ICOP": "copyright",
                b"ICMT": "comments", b"IPRD": "product", b"ICRD": "date",
                b"ISFT": "tool"}


def parse_sf2(path: Path) -> dict:
    """Returns {"name", "presets": [{"name","bank","program"}], "info": {…}}
    — info holds the INFO-chunk metadata (author/copyright/…) when present."""
    with open(path, "rb") as f:
        cid, _ = _read_chunk_header(f)
        if cid != b"RIFF":
            raise Sf2ParseError("not a RIFF file")
        if f.read(4) != b"sfbk":
            raise Sf2ParseError("not a SoundFont (sfbk) file")

        bank_name = ""
        info: dict[str, str] = {}
        presets: list[dict] = []
        while True:
            try:
                cid, size = _read_chunk_header(f)
            except Sf2ParseError:
                break
            if cid != b"LIST":
                f.seek(size + (size & 1), 1)
                continue
            list_type = f.read(4)
            list_end = f.tell() + size - 4
            if list_type == b"INFO":
                while f.tell() < list_end:
                    sub_id, sub_size = _read_chunk_header(f)
                    data = f.read(sub_size + (sub_size & 1))[:sub_size]
                    field = _INFO_FIELDS.get(sub_id)
                    if field:
                        text = data.split(b"\0")[0].decode(
                            "latin-1", "replace").strip()
                        if text:
                            info[field] = text[:300]
                bank_name = info.get("name", "")
                f.seek(list_end)
            elif list_type == b"pdta":
                while f.tell() < list_end:
                    sub_id, sub_size = _read_chunk_header(f)
                    if sub_id == b"phdr":
                        raw = f.read(sub_size + (sub_size & 1))[:sub_size]
                        # 38-byte records; last record is the EOP terminator
                        for off in range(0, len(raw) - 38, 38):
                            name, program, bank = struct.unpack_from(
                                "<20sHH", raw, off)
                            presets.append({
                                "name": name.split(b"\0")[0]
                                .decode("latin-1", "replace").strip(),
                                "program": program,
                                "bank": bank,
                            })
                    else:
                        f.seek(sub_size + (sub_size & 1), 1)
                f.seek(list_end)
            else:
                f.seek(list_end)
        return {"name": bank_name, "presets": presets, "info": info}


# --- preset inventory cache (SQLite settings table) ------------------------

def get_preset_inventory(asset_id: str, path: Path) -> dict | None:
    # v2: cache key versioned — older entries lack the INFO metadata
    key = f"sf2_presets2:{asset_id}"
    row = get_db().execute("SELECT value FROM settings WHERE key=?",
                           (key,)).fetchone()
    if row:
        return json.loads(row["value"])
    try:
        info = parse_sf2(path)
    except (Sf2ParseError, OSError, struct.error) as e:
        log.warning("cannot parse %s: %s", path.name, e)
        info = {"name": "", "presets": [], "error": str(e)}
    get_db().execute(
        "INSERT INTO settings (key, value) VALUES (?, ?) "
        "ON CONFLICT(key) DO UPDATE SET value=excluded.value",
        (key, json.dumps(info)))
    get_db().commit()
    return info


# --- smart matching --------------------------------------------------------

# keywords that indicate a preset suits a track type
_TRACK_KEYWORDS: dict[str, list[str]] = {
    "drums": ["drum", "kit", "standard", "percussion"],
    "bass": ["bass"],
    "guitar": ["guitar", "gtr", "nylon", "steel", "strat", "les paul", "clean",
               "overdrive", "distort"],
    "keys": ["piano", "rhodes", "organ", "keys", "clav", "harpsi", "e.piano",
             "epiano", "wurl"],
    "synth": ["synth", "lead", "saw", "square", "pad", "poly"],
    "strings": ["string", "violin", "cello", "viola", "ensemble", "orchestra"],
    "brass": ["brass", "trumpet", "sax", "trombone", "horn", "tuba"],
    "fx": ["fx", "effect", "atmosphere", "goblin", "sweep"],
    "lead_vocal": ["voice", "choir", "aah", "ooh", "vox", "vocal"],
    "backing_vocal": ["voice", "choir", "aah", "ooh", "vox", "vocal"],
}

# General MIDI program ranges per track type (fallback scoring)
_TRACK_GM_RANGES: dict[str, tuple[int, int]] = {
    "keys": (0, 23), "guitar": (24, 31), "bass": (32, 39),
    "strings": (40, 55), "brass": (56, 79), "synth": (80, 103),
    "fx": (96, 103), "lead_vocal": (52, 54), "backing_vocal": (52, 54),
}


def score_soundfont_for_track(inventory: dict, track_type: str,
                              filename: str) -> tuple[float, dict | None]:
    """Score how well a SoundFont suits a track type.
    Returns (score, best_preset)."""
    presets = inventory.get("presets", [])
    if not presets:
        return 0.0, None
    keywords = _TRACK_KEYWORDS.get(track_type, [])
    best: tuple[float, dict | None] = (0.0, None)

    if track_type == "drums":
        drum_presets = [p for p in presets if p["bank"] == 128]
        if drum_presets:
            named = next((p for p in drum_presets
                          if any(k in p["name"].lower() for k in keywords)),
                         drum_presets[0])
            return 10.0, named
        # fall through to keyword scan (some fonts keep kits in bank 0)

    fname = filename.lower()
    for p in presets:
        pname = p["name"].lower()
        score = 0.0
        if any(k in pname for k in keywords):
            score += 6.0
        if any(k in fname for k in keywords):
            score += 2.0
        gm = _TRACK_GM_RANGES.get(track_type)
        if gm and p["bank"] == 0 and gm[0] <= p["program"] <= gm[1]:
            score += 3.0
        if p["bank"] == 128 and track_type != "drums":
            score = 0.0  # never give a melodic track a drum kit
        if score > best[0]:
            best = (score, p)
    # a big GM-style bank is a decent generic fallback
    if best[0] == 0 and len(presets) > 100:
        gm = _TRACK_GM_RANGES.get(track_type)
        if gm:
            candidate = next((p for p in presets if p["bank"] == 0
                              and gm[0] <= p["program"] <= gm[1]), None)
            if candidate:
                best = (1.5, candidate)
    return best


# --- categorized instrument catalog ----------------------------------------

_CATEGORY_KEYWORDS: list[tuple[str, tuple[str, ...]]] = [
    ("Drum Kits", ("drum kit", "drumkit", "standard kit", "808", "909", "tr-")),
    ("Percussion", ("conga", "bongo", "tabla", "timbale", "cowbell", "shaker",
                    "perc", "timpani", "marimba", "xylo", "vibraphone",
                    "glocken", "steel dr")),
    ("Piano & Keys", ("piano", "rhodes", "wurl", "clav", "harpsi", "e.piano",
                      "epiano", "keys")),
    ("Organ", ("organ", "accordion", "harmonica")),
    ("Guitar", ("guitar", "gtr", "nylon", "strat", "les paul", "telecaster",
                "overdrive", "distort", "12-string", "banjo", "mandolin",
                "ukulele", "sitar")),
    ("Bass", ("bass",)),
    ("Strings", ("violin", "viola", "cello", "contrabass", "string", "fiddle",
                 "pizzicato", "harp", "orchestra")),
    ("Brass", ("trumpet", "trombone", "tuba", "horn", "brass", "flugel")),
    ("Sax & Winds", ("sax", "clarinet", "oboe", "bassoon", "flute", "piccolo",
                     "recorder", "pan flute", "whistle", "ocarina", "wind")),
    ("Voice & Choir", ("choir", "voice", "vox", "aah", "ooh", "vocal")),
    ("Synth Lead", ("lead", "saw", "square", "chiff", "charang")),
    ("Synth Pad", ("pad", "warm", "polysynth", "halo", "sweep", "atmosphere",
                   "new age", "soundtrack")),
    ("FX", ("fx", "effect", "goblin", "echoes", "sci-fi", "rain", "crystal",
            "noise", "helicopter", "seashore", "birds")),
]

_GM_CATEGORY = [
    (7, "Piano & Keys"), (15, "Percussion"), (23, "Organ"), (31, "Guitar"),
    (39, "Bass"), (47, "Strings"), (55, "Strings"), (63, "Brass"),
    (79, "Sax & Winds"), (87, "Synth Lead"), (95, "Synth Pad"), (103, "FX"),
    (111, "Guitar"), (119, "Percussion"), (127, "FX"),
]


def _categorize_preset(name: str, bank: int, program: int, font: str = "") -> str:
    """What kind of instrument a preset is. Its own name says it best, then
    the name of the file ("Guitar Pack.sf2"); the General MIDI number is only
    a last resort, because small fonts number their presets as they like."""
    if bank == 128:
        return "Drum Kits"
    for low in (name.lower(), font.lower()):
        for cat, keys in _CATEGORY_KEYWORDS:
            if any(k in low for k in keys):
                return cat
    if bank == 0:
        for hi, cat in _GM_CATEGORY:
            if program <= hi:
                return cat
    return "Other"


def instrument_catalog() -> list[dict]:
    """Every preset of every SoundFont, grouped into musician-friendly
    categories with proper instrument names (never filenames)."""
    from . import asset_repo
    by_cat: dict[str, dict[str, dict]] = {}
    for asset in asset_repo.list_assets("soundfont", include_missing=False):
        if asset.extension not in (".sf2", ".sf3"):
            continue
        inv = get_preset_inventory(asset.id, Path(asset.original_path)) or {}
        for p in inv.get("presets", []):
            name = p["name"].strip()
            if not name:
                continue
            cat = _categorize_preset(name, p["bank"], p["program"], asset.filename)
            bucket = by_cat.setdefault(cat, {})
            key = name.lower()
            if key not in bucket:  # dedupe identical preset names
                bucket[key] = {"label": name, "asset_id": asset.id,
                               "soundfont": asset.filename,
                               "bank": p["bank"], "program": p["program"]}
    # stable, musician-friendly category order
    ordered = ["Piano & Keys", "Organ", "Guitar", "Bass", "Strings", "Brass",
               "Sax & Winds", "Voice & Choir", "Synth Lead", "Synth Pad",
               "Drum Kits", "Percussion", "FX", "Other"]
    return [{"category": cat,
             "presets": sorted(by_cat[cat].values(), key=lambda x: x["label"].lower())}
            for cat in ordered if cat in by_cat and by_cat[cat]]


def tag_soundfonts() -> int:
    """Derive searchable tags for every untagged soundfont from its preset
    inventory: category tags ('drum kits', 'piano & keys', …), 'gm-bank' for
    broad General-MIDI banks. Returns how many fonts were tagged."""
    from . import asset_repo
    tagged = 0
    for asset in asset_repo.list_assets("soundfont", include_missing=False):
        if asset.tags or asset.extension not in (".sf2", ".sf3"):
            continue
        inv = get_preset_inventory(asset.id, Path(asset.original_path))
        presets = (inv or {}).get("presets", [])
        if not presets:
            continue
        cats: dict[str, int] = {}
        for p in presets:
            cat = _categorize_preset(p.get("name", ""), p["bank"], p["program"],
                                     asset.filename)
            cats[cat] = cats.get(cat, 0) + 1
        ranked = sorted(cats.items(), key=lambda x: -x[1])
        tags = [c.lower() for c, _ in ranked[:4]]
        if len(cats) >= 6 and len(presets) >= 60:
            tags.insert(0, "gm-bank")
        info = (inv or {}).get("info", {})
        desc = f"{len(presets)} presets: " \
            + ", ".join(f"{c} ({n})" for c, n in ranked[:5])
        # provenance straight from the file's INFO chunk — author/copyright
        # is often the only license signal a downloaded .sf2 carries
        extra = " · ".join(x for x in (
            info.get("name") if info.get("name", "").lower()
            not in asset.filename.lower() else "",
            f"by {info['author']}" if info.get("author") else "",
            f"© {info['copyright']}" if info.get("copyright") else "",
        ) if x)
        if extra:
            desc += f" — {extra}"
        asset_repo.update_metadata(
            asset.id, tags=tags, generated_description=desc[:400])
        tagged += 1
    return tagged


# The General MIDI sound a player in this kind of band would bring, per genre
# family (genres.py); "" is for the families that are not listed.
_WANTED: dict[str, dict[str, int]] = {
    "drums": {"": 0, "rock": 16, "dance": 24, "synthwave": 24, "hiphop": 25,
              "jazz": 32, "bossa": 40, "ballad": 8, "ambient": 40},
    "bass": {"": 33, "rock": 34, "dance": 38, "synthwave": 38, "hiphop": 38,
             "jazz": 32, "bossa": 32, "ballad": 35},
    "guitar": {"": 25, "rock": 29, "pop": 27, "dance": 27, "synthwave": 27,
               "funk": 27, "reggae": 27, "jazz": 26, "soul": 26, "hiphop": 26,
               "bossa": 24, "ambient": 27},
    "keys": {"": 0, "rock": 1, "synthwave": 5, "bossa": 4, "funk": 4,
             "soul": 4, "hiphop": 4, "reggae": 16, "schlager": 21},
    "strings": {"": 48, "synthwave": 50, "ambient": 49},
    "brass": {"": 61, "jazz": 56},
    "synth": {"": 81, "ambient": 89, "synthwave": 90, "ballad": 89,
              "soul": 89},
}
_HEAVY = ("distort", "overdrive", "metal", "hard rock", "feedback")


def _quality(asset, presets: list[dict]) -> float:
    """0-4: how much recorded sound there is behind each preset. A bank of a
    few hundred kB with a hundred instruments sounds like an old game."""
    size = asset.file_size * (7 if asset.extension == ".sf3" else 1)
    return min(max(math.log2(size / max(len(presets), 1) / 30_000), 0.0), 4.0)


def find_best_soundfont(track_type: str, family: str = ""
                        ) -> tuple[object, dict] | None:
    """The best (asset, preset) of the whole library for a track type in this
    kind of music. Returns None if nothing suitable exists."""
    from . import asset_repo, preferences
    by_family = _WANTED.get(track_type, {})
    wanted = by_family.get(family, by_family.get(""))
    best_score = 0.0
    best: tuple[object, dict] | None = None
    for asset in asset_repo.list_assets("soundfont", include_missing=False):
        # .sf3 shares the RIFF/phdr structure (samples are compressed)
        if asset.extension not in (".sf2", ".sf3"):
            continue
        inv = get_preset_inventory(asset.id, Path(asset.original_path)) or {}
        presets = inv.get("presets", [])
        quality = _quality(asset, presets)
        # program numbers only mean something in a complete bank. One good
        # bank for the whole band also makes it sound like one band.
        complete = len(presets) >= 100
        extra = quality + (3.0 if complete and quality >= 2 else 0.0) \
            + preferences.asset_boost(family, asset.id)
        for preset in presets:
            fit, _ = score_soundfont_for_track({"presets": [preset]},
                                               track_type, asset.filename)
            just_that = complete and preset["program"] == wanted \
                and preset["bank"] == (128 if track_type == "drums" else 0)
            if fit <= 0 and not just_that:
                continue
            fit = min(fit, 8.0)
            if just_that:       # an accordion has no name that says "keys"
                fit = max(fit, 5.0) + 5.0
            if track_type == "guitar" and family != "rock" and any(
                    k in f"{preset['name']} {asset.filename}".lower()
                    for k in _HEAVY):
                fit -= 6.0
            if fit + extra > best_score:
                best_score = fit + extra
                best = (asset, preset)
    if best is None:
        return None
    # a file with only this instrument can be a much richer recording
    from . import real_sounds
    return real_sounds.deeper(*best) or best
