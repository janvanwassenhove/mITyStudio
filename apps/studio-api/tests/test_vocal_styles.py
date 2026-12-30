"""Ways of singing, vocal sounds, autotune and choosing between takes."""
from __future__ import annotations

from pathlib import Path

import numpy as np
import pytest

from app.models.song import (Clip, Effect, EffectChain, LyricsLine, NoteEvent,
                             Section, SongProject, Track)
from app.services import mixing, operation_applier as oa, vocal_sounds
from app.services.audio_io import write_wav
from app.services.render.effects import _pitch_track, apply_effect_chain
from app.services.singer import engine, takes
from app.services.singer.styles import STYLES, style_of

RATE = 44100


def _song(style="pop", lines=(("ik zing een lied", 0, 4),)):
    p = SongProject(title="t", bpm=120, style=style)
    p.lyrics.language = "nl"
    s = Section(name="Verse", start_bar=0, length_bars=8)
    p.sections.append(s)
    notes = []
    for text, at, n in lines:
        p.lyrics.lines.append(LyricsLine(section_id=s.id, text=text))
        notes += [NoteEvent(midi_note=60 + i, start_beat=at + i,
                            duration_beats=0.9, syllable=w)
                  for i, w in enumerate(text.split()[:n])]
    t = Track(name="Zang", track_type="lead_vocal", demo_voice="female", clips=[
        Clip(section_id=s.id, clip_type="midi", start_beat=0,
             duration_beats=32, note_events=notes)])
    p.tracks = [t]
    return p, t


# --- the style ---------------------------------------------------------------

@pytest.mark.parametrize("song,style", [
    ("pop punk", "punk"), ("happy bossa nova pop", "pop"), ("Deep House", "dance"),
    ("jazz ballad", "jazz"),
    ("Hollandse meezinger", "singalong"), ("schlager", "singalong"),
    ("levenslied", "levenslied"), ("Nederlandstalig", "singalong"),
    ("rock, Nederlandstalig", "rock"), ("Nederlandstalige kleinkunst", "chanson"),
    ("hip hop", "rap"), ("ambient", ""), ("", "")])
def test_the_song_suggests_a_way_of_singing(song, style):
    assert style_of(song) == style


def test_a_style_reaches_the_singer_and_old_results_stay_valid():
    p, t = _song()
    ref = Path(__file__)
    ph = engine.phrases_of(p, t)[0]
    plain = engine.job_of(p, ph, 0, engine.setup_of(p, t, ref, None))
    assert "style" not in plain           # so what was sung before is found
    t.vocal_genre = "jazz"
    jazz = engine.job_of(p, ph, 0, engine.setup_of(p, t, ref, None))
    assert jazz["style"] == STYLES["jazz"][0] and jazz["out"] != plain["out"]
    # another amount of autotune: other result, same singing
    t.vocal_tune = 0.5
    tuned = engine.job_of(p, ph, 0, engine.setup_of(p, t, ref, None))
    assert tuned["raw"] == jazz["raw"] and tuned["out"] != jazz["out"]


def test_the_chat_changes_how_a_voice_sings():
    p, _ = _song("punk")
    p.tracks = []
    oa.op_create_vocal_track(p, {})
    t = p.tracks[0]
    assert t.vocal_genre == "punk"
    oa.op_set_vocal_style(p, {"track": t.name, "vocal_genre": "rap"})
    assert (t.vocal_genre, t.vocal_style) == ("rap", "rap")
    oa.op_set_vocal_style(p, {"track": t.name, "vocal_genre": "neutral",
                              "autotune": 0.4, "sound": "hall"})
    assert (t.vocal_genre, t.vocal_style, t.vocal_tune) == ("", "sing", 0.4)
    assert any(e.effect_type == "reverb" for e in t.effects.effects)
    for bad in ({}, {"vocal_genre": "polka"}, {"sound": "x"},
                {"autotune": "veel"}, {"vocal_style": "x"}):
        with pytest.raises(oa.OperationError):
            oa.op_set_vocal_style(p, {"track": t.name, **bad})


def test_jazz_singing_swings_along_with_the_drums():
    from app.services.music_gen import generate_vocal_melody
    text = ["De straat is leeg de lampen branden zacht vannacht"] * 2

    def offbeats(style):
        p, _ = _song(style)
        p.id = "vast"
        c = generate_vocal_melody(p, p.sections[0], text)
        return [round(n.start_beat % 1, 1) for n in c.note_events]
    assert 0.5 in offbeats("pop") and 0.7 not in offbeats("pop")
    assert 0.7 in offbeats("jazz") and 0.5 not in offbeats("jazz")


# --- the sound ---------------------------------------------------------------

def test_every_sound_is_made_of_real_settings():
    from app.models.effect_params import known_params
    p, _ = _song()
    for name in vocal_sounds.SOUNDS:
        for e in vocal_sounds.effects_of(p, name):
            wanted = {k: v for k, v in e.params.items() if k != vocal_sounds.AUTO}
            assert known_params(e.effect_type, wanted) == (wanted, []), name
    assert {s[2] for s in STYLES.values()} <= set(vocal_sounds.SOUNDS)


def test_a_sound_replaces_the_last_one_and_keeps_own_effects():
    p, t = _song("rock")
    t.effects.effects = [Effect(effect_type="chorus")]
    mixing.apply_default_mix(p)
    kinds = [e.effect_type for e in t.effects.effects]
    assert "distortion" in kinds and "chorus" in kinds     # rock, by itself
    vocal_sounds.put_on(p, t, "autotune")
    assert t.vocal_tune == 1
    mixing.apply_default_mix(p)                             # keeps the choice
    kinds = [e.effect_type for e in t.effects.effects]
    assert "distortion" not in kinds and kinds.count("reverb") == 1
    vocal_sounds.put_on(p, t, "warm")
    assert t.vocal_tune == 0 and "chorus" in \
        [e.effect_type for e in t.effects.effects]


def test_options_for_the_screen(client):
    r = client.get("/api/settings/vocal-options?style=pop punk&bpm=150").json()
    assert r["suggested_style"] == "punk" and r["sound_for_style"][""] == "punk"
    assert set(r["styles"]) == set(STYLES)
    assert r["sounds"]["pop"][0]["effect_type"] == "eq"


def _voice(seconds=2.0, cents=40.0):
    """A hum with overtones, 40 cents too high and with vibrato."""
    t = np.arange(int(seconds * RATE)) / RATE
    midi = 57 + cents / 100 + 0.2 * np.sin(2 * np.pi * 5 * t)
    phase = 2 * np.pi * np.cumsum(440 * 2 ** ((midi - 69) / 12)) / RATE
    x = sum(np.sin(k * phase) * a for k, a in ((1, .5), (2, .35), (3, .3), (6, .1)))
    return np.repeat(x[:, None], 2, axis=1).astype(np.float32) * 0.3


def _fx(data, kind, **params):
    out, warnings = apply_effect_chain(data, RATE, EffectChain(effects=[
        Effect(effect_type=kind, params=params)]))
    assert not warnings and out.shape == data.shape and np.isfinite(out).all()
    return out


def test_autotune_goes_to_the_note_and_keeps_the_voice():
    x = _voice()
    y = _fx(x, "autotune", root=9, strength=1, speed=1)

    def cents(a):
        f = _pitch_track(a[RATE // 2:-RATE // 2].mean(axis=1), RATE, 512)
        return 1200 * np.log2(f[f > 0] / 220)
    assert np.median(cents(x)) > 30
    assert abs(np.median(cents(y))) < 8 and np.std(cents(y)) < 10
    # no gaps or bumps where the pieces meet
    level = np.sqrt(np.mean(y[4410:-4410, 0].reshape(-1, 882) ** 2, axis=1))
    assert level.std() / level.mean() < 0.1


def test_reverb_dies_out_like_a_room():
    x = np.zeros((3 * RATE, 2), np.float32)
    x[100] = 1
    y = _fx(x, "reverb", mix=1, decay=0.6)

    def db(a, b):
        return 10 * np.log10(np.mean(y[int(a * RATE):int(b * RATE)] ** 2) + 1e-20)
    steps = [db(a, a + 0.2) for a in np.arange(0.1, 1.5, 0.2)]
    assert all(5 < a - b < 14 for a, b in zip(steps, steps[1:]))   # evenly
    assert abs(np.corrcoef(y[2000:20000].T)[0, 1]) < 0.2           # wide


def test_the_deesser_only_touches_sharp_sounds():
    rng = np.random.default_rng(1)
    x = _voice()
    hiss = np.diff(rng.standard_normal(RATE // 5 + 1)) * 0.08
    x[RATE:RATE + len(hiss)] = hiss[:, None]
    y = _fx(x, "deesser", amount=1)
    part = slice(RATE + 1000, RATE + len(hiss) - 1000)
    assert np.std(y[part]) < 0.6 * np.std(x[part])
    assert np.allclose(y[5000:RATE - 5000], x[5000:RATE - 5000], atol=0.01)


def test_the_doubler_makes_it_wide():
    y = _fx(_voice(), "doubler", mix=0.5)
    assert np.corrcoef(y[4000:].T)[0, 1] < 0.98


# --- autotune while singing --------------------------------------------------

def test_the_sung_pitch_is_drawn_to_the_notes():
    hop = 0.02
    t = np.arange(100) * hop
    notes = [{"onset": 0.0, "offset": 0.95, "pitch": 60},
             {"onset": 1.0, "offset": 1.95, "pitch": 64}]
    want = np.where(t < 0.97, 60, 64)
    sung = want + 0.4 + 0.3 * np.sin(2 * np.pi * 5 * t)
    f0 = 440 * 2 ** ((sung - 69) / 12)
    f0[45:50] = 0

    def off(amount):
        out = takes.tune_f0(f0, hop, notes, amount)
        assert (out[45:50] == 0).all()
        v = out > 0
        return (69 + 12 * np.log2(out[v] / 440)) - want[v]
    assert np.allclose(off(0), (sung - want)[f0 > 0])
    half, hard = off(0.5), off(1.0)
    assert 0.1 < half.mean() < 0.3 and half.std() > 0.15       # vibrato stays
    assert np.abs(hard).max() < 0.01


# --- stutters ----------------------------------------------------------------

def test_a_stutter_is_sung_again():
    wer, dropped, extra = takes.compare_words(
        "Blijf nog even hier bij mij vannacht",
        "Blijf nog even hier bij mij vanaf vannacht.")
    assert (dropped, extra) == (0, 1)
    assert not takes.good_enough(wer, 25, 0.1, dropped, extra)
    # one word written as two is no stutter
    assert takes.compare_words("bij mij vannacht", "bij mij van nacht") == (0, 0, 0)


# --- quick words --------------------------------------------------------------

def _quick(lines=2, gap=0.24, start=0.0, **kw):
    """Lines of eight syllables, as in fast punk."""
    notes = [{"pitch": 60, "start": start + 2.2 * k + gap * i,
              "end": start + 2.2 * k + gap * (i + 0.95)}
             for k in range(lines) for i in range(8)]
    return engine.Phrase(["la " * 8] * lines, notes, **kw)


def test_quick_phrases_are_sung_slower():
    ph = _quick()
    assert 1.7 <= ph.slow <= 2.2
    notes = ph.relative_notes()
    assert notes[0]["onset"] == engine.LEAD
    assert notes[8]["onset"] == pytest.approx(engine.LEAD + 2.2 * ph.slow, abs=.01)
    # at an ordinary tempo, and for rap, nothing changes
    assert _quick(1, gap=0.45).slow == 1 and _quick(spoken=True).slow == 1
    p, t = _song()
    job = engine.job_of(p, _quick(), 0, engine.Setup(
        "nl", "", "", 0.0, "v", Path("ref"), "male"))
    assert job["bpm"] == p.bpm / job["slow"] and job["lead"] == engine.LEAD


def test_a_slow_phrase_fits_the_model():
    p, t = _song()
    p.lyrics.lines, clip = [], t.clips[0]
    clip.note_events = []
    for k in range(12):
        text = " ".join(["la"] * 8)
        p.lyrics.lines.append(LyricsLine(section_id=p.sections[0].id, text=text))
        clip.note_events += [NoteEvent(midi_note=60, start_beat=5 * k + i * 0.5,
                                       duration_beats=0.45, lyric_syllable="la")
                             for i in range(8)]
    phrases = engine.phrases_of(p, t)
    assert sum(len(ph.lines) for ph in phrases) == 12
    assert all(ph.slow > 1 and ph.relative_notes()[-1]["offset"]
               <= engine.MAX_PHRASE + engine.LEAD + 0.01 for ph in phrases)
    # the voice is made again for a song that had them, and only then
    from app.services import vocal_engine as ve
    assert ve.vocal_fingerprint(p, t).endswith(":quick")
    assert not ve.vocal_fingerprint(*_song()).endswith(":quick")


def test_speeding_up_keeps_pitch_and_place():
    sr, lead, speed = 24000, 0.25, 1.8
    t = np.arange(int(4 * sr)) / sr
    w = np.where((t > lead) & (t < 3.2), np.sin(2 * np.pi * 220 * t), 0)
    out = takes.faster(w.astype(np.float32), sr, speed, lead)
    loud = np.flatnonzero(np.abs(out) > 0.3) / sr
    assert loud[0] == pytest.approx(lead, abs=0.02)
    assert loud[-1] == pytest.approx(lead + (3.2 - lead) / speed, abs=0.03)
    part = out[int(0.5 * sr):int(1.5 * sr)]
    peak = np.argmax(np.abs(np.fft.rfft(part))) * sr / len(part)
    assert peak == pytest.approx(220, abs=2)
    rms = np.sqrt(np.convolve(part ** 2, np.ones(480) / 480, "valid"))
    assert rms.min() > 0.6                                 # no holes, no stutter
    assert takes.faster(w, sr, 1.0, lead) is w


def test_vibrato_is_calmed_before_speeding_up():
    t = np.arange(150) * 0.02
    f0 = 220 * 2 ** (0.5 * np.sin(2 * np.pi * 5.5 * t) / 12)
    calm = takes.tune_f0(f0, 0.02, [{"onset": 0, "offset": 3, "pitch": 57}],
                         0.0, 0.3)
    assert np.std(calm[20:-20]) < 0.45 * np.std(f0[20:-20])


def test_lines_that_did_not_come_through_are_named():
    lines = ["De hond slaapt op de mat", "De kat zit in het raam",
             "En niemand doet de deur dicht"]
    assert takes.unheard_lines(lines, " ".join(lines)) == []
    assert takes.unheard_lines(
        lines, "De hond slaapt op de mat. En niemand doet de deur dicht.") \
        == [lines[1]]
    # one wrong word is no reason to complain
    assert takes.unheard_lines(lines[:1], "de hond slaap op een mat") == []
    assert takes.unheard_lines(lines[:1], "") == lines[:1]


# --- choosing between takes --------------------------------------------------

def test_choosing_another_take(client, workspace, monkeypatch):
    from app.services import project_repo, vocal_engine as ve
    ref = workspace.root / "ref.wav"
    write_wav(ref, np.zeros((RATE, 1), np.float32), RATE)
    monkeypatch.setattr(ve.Voice, "reference", lambda self: (ref, None))
    p, t = _song(lines=(("ik zing een lied", 0, 4), ("ik zing een lied", 16, 4)))
    project_repo.save_project(p)
    line = p.lyrics.lines[0].id
    url = f"/api/projects/{p.id}/lyrics/lines/{line}"
    assert client.get(f"{url}/versions").json() == []
    best = Path(engine.job_of(p, engine.phrases_of(p, t)[0], 0,
                              engine.setup_of(p, t, ref, None))["out"])
    for k, level in enumerate((0.1, 0.2)):
        write_wav(takes.version_path(best, k),
                  np.full((3 * RATE, 1), level, np.float32), RATE)
    assert client.get(f"{url}/versions").json() == [
        {"take": 0, "pick": 0, "current": True},
        {"take": 0, "pick": 1, "current": False}]
    r = client.get(f"{url}/versions/0/1/audio")
    assert r.status_code == 200 and r.content[:4] == b"RIFF"
    assert client.get(f"{url}/versions/0/7/audio").status_code == 404
    before = ve.vocal_fingerprint(p, t)
    body = {"take": 0, "pick": 1}
    assert client.put(f"{url}/version", json=body).status_code == 200
    p = project_repo.load_project(p.id)
    # the same words elsewhere follow
    assert [(ln.take, ln.pick) for ln in p.lyrics.lines] == [(0, 1), (0, 1)]
    assert ve.vocal_fingerprint(p, p.tracks[0]) != before
    assert client.put(f"{url}/version", json={"take": 3, "pick": 0}
                      ).status_code == 404
    assert client.get(f"/api/projects/{p.id}/lyrics/lines/x/versions"
                      ).status_code == 404


# --- the worker that waits ---------------------------------------------------

def test_the_worker_waits_for_more_work(workspace, monkeypatch, tmp_path):
    """A stand-in process: loads once, then answers every jobs file."""
    import sys
    fake = tmp_path / "worker" / "sing.py"
    fake.parent.mkdir()
    fake.write_text("""
import json, os, sys, pathlib
for line in sys.stdin:
    for j in json.loads(pathlib.Path(line.strip()).read_text())["jobs"]:
        if j.get("die"):
            sys.exit(3)
        pathlib.Path(j["out"]).write_text(str(os.getpid()))
    print(json.dumps({"event": "finished"}), flush=True)
""")
    monkeypatch.setattr(engine, "HERE", tmp_path)
    monkeypatch.setattr(engine, "python_exe", lambda: Path(sys.executable))
    monkeypatch.setattr(engine, "keep_loaded", True)
    made = [workspace.root / f"{i}.txt" for i in range(4)]
    try:
        engine.run_worker([{"out": str(made[0])}])
        engine.run_worker([{"out": str(made[1])}])
        assert made[0].read_text() == made[1].read_text()
        # it went away while waiting: a new one, without an error
        engine._running.kill()
        engine._running.wait()
        engine.run_worker([{"out": str(made[2])}])
        assert made[2].read_text() != made[0].read_text()
        with pytest.raises(engine.SingerError):
            engine.run_worker([{"out": str(made[3]), "die": True}])
        assert engine._running is None
    finally:
        engine.close_worker()


def test_a_take_an_octave_too_low_is_brought_back():
    notes = [{"pitch": 66, "onset": 0.0, "offset": 0.5},
             {"pitch": 69, "onset": 0.5, "offset": 1.0}]
    hz = [440 * 2 ** ((n["pitch"] - 69) / 12) for n in notes]
    f0 = np.repeat(hz, 25)
    f0[::7] = 0
    assert takes.octave_off(f0, 0.02, notes) == 0
    assert takes.octave_off(f0 / 2, 0.02, notes) == 12
    assert takes.octave_off(f0 * 1.06, 0.02, notes) == 0
    assert takes.octave_off(np.zeros(50), 0.02, notes) == 0


def _hz(x, rate):
    spec = np.abs(np.fft.rfft(x * np.hanning(len(x)), 8 * len(x)))
    return np.argmax(spec) * rate / (8 * len(x))


def test_bending_changes_the_pitch_and_not_the_timing():
    rate, n = 24000, 48000
    t = np.arange(n) / rate
    w = np.sin(2 * np.pi * 220 * t).astype(np.float32)
    w[:12000] = w[36000:] = 0                          # sound from 0.5 to 1.5
    f0 = np.where((np.arange(100) >= 25) & (np.arange(100) < 75), 220.0, 0.0)
    out = takes.bend(w, rate, f0, f0 * 1.05, 0.02)
    assert len(out) == n
    assert abs(_hz(out[16000:32000], rate) - 231) < 1.5
    loud = np.flatnonzero(np.abs(out) > 0.3) / rate
    assert abs(loud[0] - 0.5) < 0.03 and abs(loud[-1] - 1.5) < 0.03
    assert np.allclose(takes.bend(w, rate, f0, f0, 0.02), w, atol=1e-6)


def test_the_words_of_the_take_get_the_colour_of_the_voice():
    rate, n = 24000, 48000
    rng = np.random.default_rng(1)
    beat = (np.arange(n) // 1200 % 2).astype(np.float32)   # quick syllables
    sung = rng.normal(0, 0.1, n).astype(np.float32) * beat
    dark = np.convolve(rng.normal(0, 0.1, n), np.ones(12) / 12, "same")
    out = takes.colour(sung, dark.astype(np.float32), rate)
    assert len(out) == n

    def tilt(x):
        s = np.abs(np.fft.rfft(x)) ** 2
        k = len(s) // 6                                    # 2 kHz
        return 10 * np.log10(s[2 * k:].sum() / s[:k].sum())
    assert abs(tilt(out) - tilt(dark)) < 3 < tilt(sung) - tilt(dark)
    # the syllables stay apart although the voice mumbles through
    on = np.sqrt(np.mean(out[beat == 1] ** 2))
    assert np.sqrt(np.mean(out[beat == 0] ** 2)) < 0.3 * on
    same = takes.colour(sung, sung, rate)
    assert np.allclose(same[2000:-2000], sung[2000:-2000], atol=2e-3)
