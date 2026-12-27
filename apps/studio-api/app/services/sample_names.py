"""What a sample's file name says: the kind of sound, its tempo and its key.

Sample packs put this in the name ("Vibrations Chill Guitar Loop 9 - 140 BPM D
Maj.wav"), which is more reliable than measuring it.
"""
from __future__ import annotations

import re
from pathlib import PurePath

_BPM = re.compile(r"(\d{2,3})\s*bpm", re.IGNORECASE)
_END = r"(?=[\s\-_.()]|$)"
# with major/minor it is a key anywhere; a bare letter only after a dash, after
# the tempo or as the last word ("Type A Beat" is not in A)
_KEY = re.compile(r"(?:^|[\s\-_])([A-G][#b]?)\s?((?i:maj(?:or)?|min(?:or)?)|m)" + _END)
_BARE_KEY = re.compile(r"(?:-\s*|(?i:bpm)[\s\-_]+|[\s_](?=[A-G][#b]?$))([A-G][#b]?)" + _END)

# genres that carry an instrument in their name
_GENRES = re.compile(r"future bass|bass house|drum (?:and|n|&) bass|bass drop")

# first match wins: the precise word before the general one, so a "Guitar
# Melody Loop" is a guitar and a "Kick Drum" a kick
KINDS: list[tuple[str, str]] = [
    ("drums", r"drum loops?|top loops?|percussion loops?|full drums?|drum fills?|breakbeats?|beats?"),
    ("kick", r"kicks?|kik"),
    ("snare", r"snares?|claps?|snaps?|rimshots?|rims?"),
    ("hihat", r"hi ?hats?|hats?|cymbals?|crash(?:es)?|rides?|sizzle"),
    ("percussion", r"perc(?:ussion|s)?|shakers?|tambourines?|congas?|bongos?|toms?|cowbells?|"
                   r"timpani|cabasa|triangles?|woodblocks?"),
    ("vocal", r"vocals?|vox|voices?|acapellas?|ad libs?|vocoder|choirs?|chants?|phrases?|spoken|rap"),
    ("bass", r"bass(?:es|line)?|808s?|subs?"),
    ("guitar", r"guitars?|gtr|banjo|ukulele|mandolin"),
    ("keys", r"pianos?|keys|organs?|rhodes|wurli(?:tzer)?|clav(?:inet)?|bells?|xylophone|marimba|"
             r"vibraphone|celesta|harpsichord"),
    ("orchestra", r"strings?|violins?|cellos?|brass|horns?|trumpets?|trombones?|sax(?:ophone)?s?|"
                  r"flutes?|harps?|orchestra(?:l)?|clarinet|oboe"),
    ("fx", r"fx|risers?|impacts?|noises?|sweeps?|foley|ambiences?|ambient|reverse|transitions?|"
           r"build ?ups?|downlifters?|uplifters?|swipes?|vinyl|sirens?|scratch(?:es)?|tension"),
    ("drums", r"drums?|fills?|breaks?|808 loops?"),
    ("melody", r"synths?|leads?|pads?|plucks?|arps?|chords?|melod(?:y|ies|ic)|drops?|breakdowns?|juno|"
               r"jupiter|prophet|(?:memory)?moog|ob ?x?a?|oberheim|saws?|stabs?|sequences?|music"),
]
_COMPILED = [(kind, re.compile(rf"\b(?:{words})\b")) for kind, words in KINDS]
KIND_NAMES = list(dict.fromkeys(k for k, _ in KINDS)) + ["other"]


def _words(filename: str) -> str:
    """The name in plain lowercase words, numbers loose from letters."""
    stem = PurePath(filename).stem
    stem = re.sub(r"([a-z])([A-Z])", r"\1 \2", stem)
    return re.sub(r"[^a-z0-9#&]+", " ", stem.lower()).strip()


def kind_of(filename: str) -> str:
    words = _words(filename)
    plain = _GENRES.sub(" ", words)
    for kind, pattern in _COMPILED:
        if pattern.search(plain):
            return kind
    # nothing but a genre, or a tempo and a key: that is music
    musical = plain != words or (bpm_of(filename) and key_of(filename))
    return "melody" if musical else "other"


def bpm_of(filename: str) -> float | None:
    m = _BPM.search(filename)
    bpm = int(m.group(1)) if m else 0
    return float(bpm) if 40 <= bpm <= 220 else None


def key_of(filename: str) -> str | None:
    stem = PurePath(filename).stem
    m = _KEY.search(stem)
    if m:
        # a lone "m" is minor; "M"/"maj" is major
        return f"{m.group(1)} {'major' if m.group(2).lower().startswith('ma') else 'minor'}"
    m = _BARE_KEY.search(stem)
    return m.group(1) if m else None


def title_of(filename: str) -> str:
    """The name without what is shown next to it anyway: tempo and key."""
    stem = PurePath(filename).stem
    out = _BPM.sub(" ", stem)
    out = _KEY.sub(" ", out, count=1) if _KEY.search(stem) \
        else re.sub(r"(?:-\s*|[\s_])[A-G][#b]?$", " ", out)
    out = re.sub(r"[\s_]+", " ", out)
    out = re.sub(r"(?:\s*-\s*)+$|^(?:\s*-\s*)+", "", re.sub(r"\s-(?:\s-)*\s", " - ", out)).strip(" -")
    return out or stem
