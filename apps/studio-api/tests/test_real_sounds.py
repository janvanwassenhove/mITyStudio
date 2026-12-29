"""Real recordings first: which one is chosen, and what belongs to an
instrument."""
import struct
from types import SimpleNamespace

import numpy as np
import pytest

from app.models.effect_params import EFFECT_PARAMS
from app.models.song import (Clip, Effect, EffectChain, InstrumentConfig,
                             NoteEvent, SongProject, Track)
from app.services import fuller, mixing, real_sounds
from app.services.render import effects, stem_effects
from app.services.render.effects import apply_effect_chain

RATE = 44100


@pytest.fixture(autouse=True)
def _own_workspace(workspace):
    yield


# --- looking into a file -----------------------------------------------------

def _sf2(path, zones, name=b"Paper Guitar"):
    """A SoundFont with one preset; zones: (low, high key, strengths, seconds)."""
    def chunk(cid, body):
        return cid + struct.pack("<I", len(body)) + body + b"\0" * (len(body) & 1)
    ibag, igen, shdr, at = b"", b"", b"", 0
    for i, (lo, hi, vel, sec) in enumerate(zones):
        ibag += struct.pack("<HH", len(igen) // 4, 0)
        igen += struct.pack("<HHHHHH", 43, lo | hi << 8, 44, vel, 53, i)
        shdr += struct.pack("<20sIIIIIBbHH", b"s", at, at + int(sec * RATE), 0, 0,
                            RATE, 60, 0, 0, 1)
        at += int(sec * RATE)
    ibag += struct.pack("<HH", len(igen) // 4, 0)
    pdta = b"pdta" + chunk(b"phdr", struct.pack("<20sHHHIII", name, 3, 0, 0, 0, 0, 0)
                           + struct.pack("<20sHHHIII", b"EOP", 0, 0, 1, 0, 0, 0)) \
        + chunk(b"pbag", struct.pack("<HHHH", 0, 0, 1, 0)) \
        + chunk(b"pgen", struct.pack("<HH", 41, 0)) \
        + chunk(b"inst", struct.pack("<20sH20sH", b"i", 0, b"EOI", len(zones))) \
        + chunk(b"ibag", ibag) + chunk(b"igen", igen) + chunk(b"shdr", shdr)
    body = b"sfbk" + chunk(b"LIST", b"INFO") + chunk(b"LIST", pdta)
    path.write_bytes(chunk(b"RIFF", body))
    return path


def test_how_much_recording_is_behind_a_sound(tmp_path):
    soft, hard = 0 | 63 << 8, 64 | 127 << 8
    p, = real_sounds._read(_sf2(tmp_path / "g.sf2", [
        (40, 59, soft, 2), (40, 59, hard, 3), (60, 80, soft, 1)]))
    assert (p["name"], p["program"], p["seconds"], p["strengths"]) \
        == ("Paper Guitar", 3, 6.0, 2)
    assert real_sounds._has(p, (40, 80)) and not real_sounds._has(p, (39,))


# --- choosing ----------------------------------------------------------------

def _asset(name, size=1):
    return SimpleNamespace(id=name, filename=name, original_path=name, is_missing=False,
                           extension=name[-4:], file_size=size)


def _preset(name, seconds, strengths=1, program=0, bank=0, keys=((0, 127),)):
    return {"name": name, "seconds": seconds, "strengths": strengths,
            "program": program, "bank": bank, "keys": [list(k) for k in keys]}


@pytest.fixture
def library(monkeypatch):
    """A complete bank, and files with one instrument: {file: (preset, heard)}."""
    from app.services import asset_repo, capabilities
    fonts = {"bank.sf2": [_preset(f"Sound {i}", 20, program=i) for i in range(119)]
             + [_preset("Standard", 100, 7, 0, 128)]}
    heard = {"bank.sf2": [[-20, 0]] * 7}

    def add(name, preset, plays=None):
        fonts[name] = [preset]
        heard[name] = plays or [[-25, 2]] * 5
    monkeypatch.setattr(asset_repo, "list_assets",
                        lambda *a, **k: [_asset(n) for n in fonts])
    monkeypatch.setattr(asset_repo, "get_asset",
                        lambda i: _asset(i) if i in fonts else None)
    monkeypatch.setattr(capabilities, "fluidsynth_path", lambda: "fluidsynth")
    monkeypatch.setattr(real_sounds, "_presets", lambda a: fonts[a.id])
    monkeypatch.setattr(real_sounds, "_heard", lambda a, p, k: heard[a.id])
    return add


def _best(program, bank=0, notes=()):
    found = real_sounds.deeper(_asset("bank.sf2"), {"bank": bank, "program": program}, notes)
    return found and found[0].filename


def test_the_richest_recording_of_the_same_instrument(library):
    assert _best(25) is None                          # the bank is all there is
    library("Steel Guitar small.sf2", _preset("Steel Guitar", 30))
    assert _best(25) is None                          # hardly more than the bank
    library("Acoustic Guitar.sf2", _preset("Paper Guitar", 400, 7))
    library("Acoustic Bass.sf2", _preset("Bass", 900, 7))
    assert _best(25) == "Acoustic Guitar.sf2"
    assert _best(27) is None                          # an electric one is another thing
    assert _best(81) is None


def test_it_must_have_the_notes_and_play_them_well(library):
    library("Acoustic Guitar.sf2", _preset("Guitar", 400, 7, keys=((40, 76),)))
    assert _best(25, notes={45, 70}) and _best(25, notes={45, 90}) is None
    octave_low = [[-25, -1200]] * 5
    library("Acoustic Guitar.sf2", _preset("Guitar", 400, 7), octave_low)
    assert _best(25) is None
    library("Acoustic Guitar.sf2", _preset("Guitar", 400, 7),
            [[-25, 1]] * 4 + [[-180, None]])          # one note is missing
    assert _best(25) is None
    library("Acoustic Guitar.sf2", _preset("Guitar", 400, 7),
            [[-25, 1]] * 4 + [[-25, -1898]])          # the meter, not the guitar
    assert _best(25)


def test_a_kit_without_hihat_is_not_better(library):
    library("Studio Kit.sf2", _preset("Kit", 900, 8, 0, 128), [[-22, None]] * 7)
    assert _best(0, 128) == "Studio Kit.sf2"
    library("Studio Kit.sf2", _preset("Kit", 900, 8, 0, 128),
            [[-22, None]] * 2 + [[-45, None]] + [[-22, None]] * 4)
    assert _best(0, 128) is None


def test_a_sound_chosen_with_care_only_goes_for_a_much_richer_one(library):
    library("Steel Guitar.sf2", _preset("Steel Guitar", 60))
    library("Acoustic Guitar.sf2", _preset("Paper Guitar", 200))
    mine = _asset("Steel Guitar.sf2"), {"bank": 0, "program": 0}
    assert real_sounds.deeper(*mine) is None
    library("Acoustic Guitar.sf2", _preset("Paper Guitar", 400, 7))
    assert real_sounds.deeper(*mine)[0].filename == "Acoustic Guitar.sf2"


def _part(kind, name="Part", length=2.0, **cfg):
    return Track(name=name, track_type=kind, instrument_config=InstrumentConfig(**cfg),
                 clips=[Clip(clip_type="midi", start_beat=0, duration_beats=8, note_events=[
                     NoteEvent(midi_note=n, start_beat=b * length, duration_beats=length,
                               velocity=90) for b, n in enumerate((60, 64, 67, 64))])])


def test_a_synth_part_goes_to_a_player_outside_electronic_music(library, monkeypatch):
    from app.services import sf2_parser
    asked = []
    monkeypatch.setattr(sf2_parser, "find_best_soundfont", lambda kind, family: (
        asked.append(kind), (_asset("bank.sf2"), _preset("Nice", 9, program=48)))[1])
    monkeypatch.setattr(sf2_parser, "_quality", lambda *a: 3)
    monkeypatch.setattr(sf2_parser, "get_preset_inventory", lambda *a: {"presets": []})

    def song(style, *tracks):
        p = SongProject(title="x", style=style, tracks=list(tracks))
        return fuller._recorded_sounds(p)
    assert song("pop", _part("synth"))
    assert song("pop", _part("synth", length=0.5))
    assert song("pop", _part("synth"), _part("strings", soundfont_asset_id="bank.sf2"))
    assert asked == ["strings", "keys", "keys"]
    assert not song("synthwave", _part("synth"))
    library("Flute.sf2", _preset("Flute", 9))         # already someone who plays
    assert not song("pop", _part("synth", soundfont_asset_id="Flute.sf2"))


# --- what belongs to an instrument -------------------------------------------

def _put_on(style, *tracks):
    kick = _part("drums", "Drums", is_drum_kit=True)
    for n in kick.clips[0].note_events:
        n.midi_note = 36
    p = SongProject(title="x", style=style, tracks=[kick, *tracks])
    mixing.apply_default_mix(p)
    return {t.name: [e.effect_type for e in t.effects.effects] for t in p.tracks}, p


def test_every_instrument_brings_its_own_effects(library):
    library("Les Paul.sf2", _preset("Les Paul", 900))
    electric = {"soundfont_asset_id": "Les Paul.sf2"}
    fx, p = _put_on("rock", _part("guitar", "Guitar", **electric), _part("bass", "Bass"),
                    _part("keys", "Organ", program=16), _part("keys", "Rhodes", program=4),
                    _part("keys", "Piano", program=0), _part("guitar", "Folk", program=25))
    assert "amp" in fx["Guitar"] and "wah" not in fx["Guitar"]
    assert "amp" not in fx["Folk"]
    assert "rotary" in fx["Organ"] and "tremolo" in fx["Rhodes"]
    assert not {"rotary", "tremolo", "amp"} & set(fx["Piano"])
    assert "punch" in fx["Drums"] and "kick_room" in fx["Bass"]
    # an amplifier stands in the room, not the other way round
    assert fx["Guitar"].index("amp") < fx["Guitar"].index("reverb")
    mixing.apply_default_mix(p)                       # again: nothing stacks
    assert fx == {t.name: [e.effect_type for e in t.effects.effects] for t in p.tracks}
    assert "wah" in _put_on("funk", _part("guitar", "Guitar", **electric))[0]["Guitar"]
    assert "punch" not in _put_on("jazz")[0]["Drums"]


def test_echo_after_a_line_is_for_the_lead_voice():
    fx, _ = _put_on("pop", _part("lead_vocal", "Lead"), _part("backing_vocal", "Choir"))
    assert "echo_ends" in fx["Lead"] and "echo_ends" not in fx["Choir"]


# --- how they sound ----------------------------------------------------------

def _tone(hz=220.0, seconds=2.0, level=0.3):
    t = np.arange(int(seconds * RATE)) / RATE
    x = level * np.sin(2 * np.pi * hz * t)
    return np.stack([x, x], axis=1).astype(np.float32)


def _with(data, kind, kicks=(), **params):
    out, warnings = apply_effect_chain(data, RATE, EffectChain(
        effects=[Effect(effect_type=kind, params=params)]), kicks)
    assert not warnings and out.shape == data.shape and np.isfinite(out).all()
    return out


def _db(x):
    return 20 * np.log10(np.sqrt(np.mean(np.square(x))) + 1e-9)


NEW = ("punch", "amp", "rotary", "tremolo", "wah", "echo_ends", "kick_room")


@pytest.mark.parametrize("kind", NEW)
def test_an_effect_keeps_its_place_in_the_mix(kind):
    assert kind in EFFECT_PARAMS and kind in effects._PROCESSORS
    data = _tone()
    assert abs(_db(_with(data, kind)) - _db(data)) < 1.2
    assert not _with(np.zeros((RATE, 2), np.float32), kind).any()      # silence
    assert len(_with(np.zeros((10, 2), np.float32), kind)) == 10


def test_punch_brings_what_is_between_the_hits_forward():
    hit = np.exp(-np.arange(RATE // 2) / (0.03 * RATE)) + 0.02
    x = np.tile(hit * np.sin(np.arange(RATE // 2) * 0.1), 4)
    data = np.stack([x, x], axis=1).astype(np.float32) * 0.5
    out = _with(data, "punch", amount=0.6)

    def between(y):
        part = y[RATE // 4:RATE // 2]
        return _db(part) - _db(y[:RATE // 20])
    assert between(out) > between(data) + 2


def test_amp_adds_warmth_and_takes_the_fizz_away():
    def at(x, hz):
        spec = np.abs(np.fft.rfft(x[:RATE, 0]))
        return 20 * np.log10(spec[int(hz)] + 1e-9)
    out = _with(_tone(220), "amp", drive=5)
    assert at(out, 440) > at(_tone(220), 440) + 30    # overtones
    assert _db(_with(_tone(220) + _tone(9000), "amp")) < 0
    both = _with(_tone(400) + _tone(9000), "amp", drive=1)
    assert at(both, 9000) < at(both, 400) - 25


def test_rotary_and_tremolo_move_from_side_to_side():
    for kind in ("rotary", "tremolo"):
        out = _with(_tone(1500), kind)
        side = [_db(out[i:i + 1000, 0]) - _db(out[i:i + 1000, 1])
                for i in range(2000, len(out) - 1000, 1000)]
        assert max(side) > 0.8 and min(side) < -0.8, kind


def test_wah_opens_with_a_hard_note():
    rng = np.random.default_rng(1)
    noise = rng.standard_normal((RATE * 2, 2)).astype(np.float32) * 0.02
    noise[RATE:] *= 8
    out = _with(noise, "wah", mix=1)

    def bright(x):
        spec = np.abs(np.fft.rfft(x[:, 0])) ** 2
        hz = np.fft.rfftfreq(len(x), 1 / RATE)
        return spec[(hz > 1500) & (hz < 2600)].sum() / spec[(hz > 300) & (hz < 500)].sum()
    assert bright(out[RATE + 8000:]) > 3 * bright(out[8000:RATE - 4000])


def test_echo_only_after_the_last_word():
    line, rest = _tone(300, 1.5), np.zeros((RATE * 2, 2), np.float32)
    data = np.vstack([line, rest, line, rest])
    out = _with(data, "echo_ends", mix=0.4, time_seconds=0.5)
    added = out - data
    assert _db(added[:RATE]) < -60                    # nothing under the words
    after = added[int(1.6 * RATE):int(2.0 * RATE)]
    assert -40 < _db(after) < _db(line) - 6
    assert _db(added[int(3.6 * RATE):int(4.4 * RATE)]) < -40


def test_bass_steps_back_at_the_bass_drum():
    out = _with(_tone(80), "kick_room", kicks=(0.5, 1.5), amount_db=6,
                release_seconds=0.1)
    ratio = np.abs(out[:, 0]).max() / 0.3
    assert ratio == pytest.approx(1, abs=0.01)

    def level(s):
        return _db(out[int(s * RATE):int((s + 0.0125) * RATE)])
    assert level(0.5) < level(1.0) - 4 and level(1.5) < level(1.0) - 4
    assert abs(level(0.7) - level(1.0)) < 0.2


def test_the_song_says_when_the_bass_drum_plays():
    _, p = _put_on("pop", _part("bass", "Bass"))
    p.bpm = 120
    assert stem_effects._kicks(p) == (0.0, 1.0, 2.0, 3.0)
    p.tracks[0].mute = True
    assert stem_effects._kicks(p) == ()
