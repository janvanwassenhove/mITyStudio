"""Chord symbols as people write them ("F#m7b5", "C7/G") -> notes."""
from __future__ import annotations

import re

_LETTER = {"C": 0, "D": 2, "E": 4, "F": 5, "G": 7, "A": 9, "B": 11}
_SHARP = ["C", "C#", "D", "D#", "E", "F", "F#", "G", "G#", "A", "A#", "B"]
_FLAT = ["C", "Db", "D", "Eb", "E", "F", "Gb", "G", "Ab", "A", "Bb", "B"]
_SYMBOL = re.compile(r"^([A-G])([#b]?)([^/]*)(?:/([A-G])([#b]?))?$")
_KIND = re.compile(
    r"^(?P<minor>maj|min|mi(?!n)|m(?!aj)|-)?(?P<rest>.*)$")
# what may follow the root, longest first
_PARTS = [("maj13", (11, 14, 21)), ("maj9", (11, 14)), ("maj7", (11,)),
          ("dim7", ()), ("dim", ()), ("aug", ()), ("sus2", ()), ("sus4", ()),
          ("sus", ()), ("add11", (17,)), ("add9", (14,)), ("add2", (14,)),
          ("add4", (17,)), ("69", (9, 14)), ("b5", ()),
          ("#5", ()), ("b9", (13,)), ("#9", (15,)), ("#11", (18,)),
          ("b13", (20,)), ("13", (10, 14, 21)), ("11", (10, 14, 17)),
          ("9", (10, 14)), ("7", (10,)), ("6", (9,)), ("5", ())]


def _clean(symbol: str) -> str:
    s = str(symbol).strip()
    for a, b in (("\u266d", "b"), ("\u266f", "#"), ("\u0394", "maj7"),
                 ("\u00f8", "m7b5"), ("\u00b0", "dim"), ("Maj", "maj"),
                 ("MA", "maj"), ("M7", "maj7"), ("+", "aug")):
        s = s.replace(a, b)
    return re.sub(r"[()\s,*]", "", s).replace("6/9", "69")


def intervals(symbol: str) -> tuple[int, list[int], int | None] | None:
    """(root 0-11, intervals above it, bass 0-11 when written) or None."""
    m = _SYMBOL.match(_clean(symbol))
    if not m:
        return None
    root = (_LETTER[m[1]] + {"#": 1, "b": -1, "": 0}[m[2]]) % 12
    bass = None if not m[4] else \
        (_LETTER[m[4]] + {"#": 1, "b": -1, "": 0}[m[5] or ""]) % 12
    rest = m[3]
    if rest.startswith("maj"):
        minor, rest = False, rest if rest[3:4].isdigit() else rest[3:]
    else:
        k = _KIND.match(rest)
        minor, rest = bool(k["minor"]), k["rest"]
    third, fifth, extra = (3 if minor else 4), 7, []
    while rest:
        for name, notes in _PARTS:
            if rest.startswith(name):
                rest = rest[len(name):]
                break
        else:
            return None
        if name.startswith("dim"):
            third, fifth = 3, 6
            extra += [9] if name == "dim7" else []
        elif name in ("aug", "#5"):
            fifth = 8
        elif name == "b5":
            fifth = 6
        elif name == "sus2":
            third = 2
        elif name in ("sus4", "sus"):
            third = 5
        elif name == "5":
            third = 7
        else:
            extra += [n for n in notes if n not in extra]
    out = [0] + ([third] if third != fifth else []) + [fifth]
    return root, out + sorted(extra), bass


def pitch_classes(symbol: str) -> list[int] | None:
    """Root first, then the other notes of the chord (0-11)."""
    found = intervals(symbol)
    if found is None:
        return None
    root, iv, _ = found
    return list(dict.fromkeys((root + i) % 12 for i in iv))


def bass_note(symbol: str) -> int | None:
    """The lowest note: the one after the slash, or the root."""
    found = intervals(symbol)
    if found is None:
        return None
    return found[0] if found[2] is None else found[2]


def transpose(symbol: str, semitones: int, flats: bool = False) -> str:
    s = _clean(symbol)
    m = _SYMBOL.match(s)
    if not m or semitones % 12 == 0:
        return str(symbol)
    names = _FLAT if flats else _SHARP

    def move(letter: str, sign: str) -> str:
        pc = _LETTER[letter] + {"#": 1, "b": -1, "": 0}[sign or ""]
        return names[(pc + semitones) % 12]
    return move(m[1], m[2]) + m[3] + (
        "/" + move(m[4], m[5]) if m[4] else "")


FLAT_MAJORS = {"F", "Bb", "Eb", "Ab", "Db", "Gb", "Cb"}
_FLAT_MINORS = {"D", "G", "C", "F", "Bb", "Eb", "Ab"}


def transpose_key(key: str, semitones: int) -> str:
    """"C major" + 4 -> "E major"."""
    m = re.match(r"\s*([A-G])([#b]?)\s*(.*)$", key)
    if not m or semitones % 12 == 0:
        return key
    minor = m[3].lower().startswith(("m", "min")) \
        and not m[3].lower().startswith("maj")
    pc = (_LETTER[m[1]] + {"#": 1, "b": -1, "": 0}[m[2]] + semitones) % 12
    flat = _FLAT[pc] in (_FLAT_MINORS if minor else FLAT_MAJORS)
    return f"{(_FLAT if flat else _SHARP)[pc]} {'minor' if minor else 'major'}"


def uses_flats(key: str) -> bool:
    m = re.match(r"\s*([A-G][#b]?)\s*(.*)$", key)
    if not m:
        return False
    minor = m[2].lower().startswith("m") and not m[2].lower().startswith("maj")
    return m[1] in (_FLAT_MINORS if minor else FLAT_MAJORS)
