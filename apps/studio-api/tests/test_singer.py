"""The singing voice: cutting songs into phrases, choosing the best take, the
12 seconds of a voice it listens to, and the installer. The model itself needs
a graphics card and is checked by hand (docs/singing-quality.md)."""
from __future__ import annotations

import hashlib
import json
from pathlib import Path

import numpy as np
import pytest

from app.models.song import (Clip, LyricsLine, NoteEvent, Section, SongProject,
                             Track)
from app.services.audio_io import read_audio, write_wav
from app.services.singer import engine, install, takes
from app.services.singer.reference import RATE, best_window, build_reference


def _song(lines: list[tuple[str, float, int]], bpm=120) -> tuple[SongProject, Track]:
    """(text, first beat, number of notes), a note per beat."""
    p = SongProject(title="t", bpm=bpm)
    p.sections = [Section(name="Verse", start_bar=0, length_bars=32)]
    track = Track(name="Lead", track_type="lead_vocal")
    for text, at, count in lines:
        p.lyrics.lines.append(LyricsLine(section_id=p.sections[0].id, text=text))
        track.clips.append(Clip(
            clip_type="midi", start_beat=at, duration_beats=count,
            section_id=p.sections[0].id,
            note_events=[NoteEvent(midi_note=60 + i, start_beat=i,
                                   duration_beats=1) for i in range(count)]))
    p.tracks = [track]
    return p, track


# --- phrases -----------------------------------------------------------------

def test_lines_close_together_are_one_phrase():
    p, track = _song([("ik zing een lied", 0, 4), ("voor jou en mij", 5, 4),
                      ("na een lange pauze", 40, 5)])
    phrases = engine.phrases_of(p, track)
    assert [ph.lines for ph in phrases] == [
        ["ik zing een lied", "voor jou en mij"], ["na een lange pauze"]]
    notes = phrases[1].relative_notes()
    assert notes[0]["onset"] == engine.LEAD          # room for a consonant


def test_phrases_stay_short_enough_for_the_model():
    p, track = _song([("een twee drie vier", i * 5.0, 4) for i in range(16)],
                     bpm=60)
    phrases = engine.phrases_of(p, track)
    assert len(phrases) > 3
    assert all(ph.notes[-1]["end"] - ph.start <= engine.MAX_PHRASE
               for ph in phrases)


def test_a_tune_is_recognised_wherever_it_returns():
    phrases = []
    for start in range(0, 400, 7):
        p, track = _song([("dit is het refrein", start, 5)], bpm=97)
        phrases.append(engine.phrases_of(p, track)[0].relative_notes())
    assert all(x == phrases[0] for x in phrases)


def test_overlapping_notes_become_one_voice():
    ph = engine.Phrase(["la la"], [
        {"pitch": 60, "start": 1.0, "end": 3.0},
        {"pitch": 62, "start": 2.0, "end": 3.0}])
    a, b = ph.relative_notes()
    assert a["offset"] == b["onset"]


def test_a_repeated_chorus_is_sung_once(workspace, fake_singer, tmp_path):
    p, track = _song([("dit is het refrein", 0, 5), ("dit is het refrein", 40, 5)])
    ref = tmp_path / "ref.wav"
    write_wav(ref, np.zeros((RATE, 1), np.float32), RATE)
    out = tmp_path / "stem.wav"
    log, warnings = engine.sing(p, track, ref, None, out)
    assert len(fake_singer) == 1 and warnings == []
    assert fake_singer[0]["lang"] == "nl"
    data, rate = read_audio(out)
    for at in (0.2, 20.2):               # beat 40 at 120 bpm
        assert np.abs(data[int(at * rate):int((at + 1) * rate)]).max() > 0.05
    assert np.abs(data[int(5 * rate):int(15 * rate)]).max() < 1e-3
    # another line: only that one is sung
    p.lyrics.lines[1].text = "dit is het einde"
    engine.sing(p, track, ref, None, out)
    assert len(fake_singer) == 2


def test_quick_lines_end_up_in_time_and_missing_words_are_told(
        workspace, fake_singer, tmp_path):
    line = "nu ga ik heel erg snel weg"                     # 7 syllables
    p, track = _song([(line, 0, 7), ("en ik kom niet meer terug", 7, 7)], bpm=250)
    ref, out = tmp_path / "ref.wav", tmp_path / "stem.wav"
    write_wav(ref, np.zeros((RATE, 1), np.float32), RATE)
    assert engine.sing(p, track, ref, None, out)[1] == []
    job, = fake_singer
    assert job["slow"] > 1.5 and job["notes"][-1]["offset"] > 5
    data, rate = read_audio(out)
    loud = np.flatnonzero(np.abs(data[:, 0]) > 0.05) / rate
    assert loud[0] < 0.05 and abs(loud[-1] - 14 * 0.24) < 0.1     # as written
    # the listener heard only the first line
    Path(job["raw"]).with_suffix(".json").write_text(json.dumps(
        {"versions": [{"heard": line}]}), encoding="utf-8")
    assert engine.sing(p, track, ref, None, out)[1] == [
        "words missing in: en ik kom niet meer terug"]


# --- choosing a take ---------------------------------------------------------

def test_words_decide_which_take_wins():
    assert takes.compare_words("Ik zing, voor jou!", "ik zing voor jou") == (0, 0, 0)
    assert takes.compare_words("ik zing", "") == (1.0, 2, 0)
    # one word swallowed: sing it again
    wer, dropped, _ = takes.compare_words("morgen is er tijd om weg te gaan",
                                          "Morgen is tijd om weg te gaan.")
    assert dropped == 1 and not takes.good_enough(wer, 30, 0.1, dropped)
    # the same sound in another spelling is not a mistake
    wer, dropped, _ = takes.compare_words("de straat is leeg",
                                          "De straat is leek.")
    assert dropped == 0 and wer < 0.1 and takes.good_enough(wer, 30, 0.1, dropped)
    assert takes.compare_words("ik zing", "ik auto")[1] == 1


# --- the reference -----------------------------------------------------------

def test_the_reference_skips_silence_and_noise(workspace, tmp_path):
    rng = np.random.default_rng(1)
    t = np.arange(15 * RATE) / RATE
    voice = 0.4 * np.sin(2 * np.pi * 180 * t)
    quiet = 0.001 * rng.standard_normal(20 * RATE)
    mono = np.concatenate([quiet, voice, quiet]).astype(np.float32)
    start, share = best_window(mono)
    assert 20 * RATE - 100 <= start <= 23 * RATE + 100 and share > 0.95

    path = tmp_path / "memo.wav"
    write_wav(path, mono[:, None], RATE)
    ref = build_reference([path])
    data, rate = read_audio(ref)
    assert rate == RATE and abs(len(data) / rate - 12) < 0.1
    assert np.sqrt(np.mean(data ** 2)) > 0.3
    assert build_reference([path]) == ref            # kept


def test_a_silent_or_missing_recording_is_explained(workspace, tmp_path):
    with pytest.raises(RuntimeError, match="no usable recording"):
        build_reference([])
    path = tmp_path / "silent.wav"
    write_wav(path, np.zeros((RATE, 1), np.float32), RATE)
    with pytest.raises(RuntimeError, match="silent"):
        build_reference([path])


# --- installing --------------------------------------------------------------

def test_model_files_are_pinned():
    from app.services.singer import model_files
    for f in model_files():
        assert len(f["sha256"]) == 64, f["path"]
        assert f["url"].startswith("https://"), f["path"]
        assert "/resolve/main/" not in f["url"], f["path"]
        assert ".." not in f["path"] and not Path(f["path"]).is_absolute()


def test_a_damaged_download_is_refused(workspace, monkeypatch, tmp_path):
    monkeypatch.setenv("MITY_SINGER_DIR", str(tmp_path / "singer"))
    src = tmp_path / "file.bin"
    src.write_bytes(b"not what was promised")
    entry = {"path": "a/file.bin", "url": src.as_uri(), "size": 21,
             "sha256": hashlib.sha256(b"the real thing").hexdigest()}
    with pytest.raises(Exception):
        install.download(entry, lambda n: None)
    assert not (tmp_path / "singer" / "a" / "file.bin").exists()


def test_status_says_what_this_computer_needs(client, monkeypatch):
    monkeypatch.setattr(install, "graphics_card",
                        lambda: {"name": "", "vram_gb": 0.0})
    monkeypatch.setattr(install, "supported", lambda: False)
    st = client.get("/api/voice/singer/status").json()
    assert st["supported"] is False and st["needed_gb"] > 15
    r = client.post("/api/voice/singer/install").json()
    assert r["started"] is False
    assert client.get("/api/voice/singer/status").json()["installing"] is False


# --- who may sing ------------------------------------------------------------

def test_a_voice_without_consent_never_sings(client, workspace, fake_singer):
    from app.models.voice import VoiceProfile
    from app.services.vocal_engine import Voice
    v = Voice("x", profile=VoiceProfile(name="x", source_recording_ids=["a"],
                                        consent_confirmed=False))
    with pytest.raises(PermissionError):
        v.reference()


def test_agents_know_the_voices(client, workspace):
    from app.services import operation_applier as oa
    from app.services.operation_planner import build_system_prompt
    p, track = _song([("ik zing een lied", 0, 4)])
    prompt = build_system_prompt(p)
    assert '"singing"' in prompt and "demo_voice" in prompt
    oa.op_assign_voice_profile(p, {"track": "Lead", "demo_voice": "male"})
    assert track.demo_voice == "male" and track.voice_profile_id is None
    with pytest.raises(oa.OperationError):
        oa.op_assign_voice_profile(p, {"track": "Lead", "demo_voice": "robot"})


def test_an_interrupted_environment_is_made_again(tmp_path, monkeypatch):
    """Closing the app halfway leaves a python.exe that has no pip."""
    from app.services.singer import install
    monkeypatch.setattr(install, "python_exe", lambda: tmp_path / "none.exe")
    assert not install._pip_works()
    monkeypatch.setattr(install, "python_exe", lambda: tmp_path / "python.exe")
    (tmp_path / "python.exe").write_bytes(b"")
    codes = iter([1, 0])
    monkeypatch.setattr(install.subprocess, "run", lambda *a, **k:
                        type("R", (), {"returncode": next(codes)})())
    assert not install._pip_works()
    assert install._pip_works()


def test_new_recordings_make_a_voice_sing_again(workspace, monkeypatch):
    from types import SimpleNamespace

    from app.services import vocal_engine as ve
    project, track = _song([("dit is een liedje", 0, 5)])
    who = SimpleNamespace(id="v1", name="A", source_recording_ids=["r1"])
    monkeypatch.setattr(ve, "resolve_voice", lambda t: ve.Voice("A", profile=who))
    before = ve.vocal_fingerprint(project, track)
    who.source_recording_ids = ["r1", "r2"]
    assert ve.vocal_fingerprint(project, track) != before


# --- another take, and stopping ----------------------------------------------

def test_sing_again_only_redoes_that_line(workspace, fake_singer, tmp_path):
    from app.services import vocal_engine as ve
    p, track = _song([("dit is het refrein", 0, 5), ("dit is het einde", 40, 4),
                      ("Dit is het refrein", 80, 5)])
    ref, out = tmp_path / "ref.wav", tmp_path / "stem.wav"
    write_wav(ref, np.zeros((RATE, 1), np.float32), RATE)
    engine.sing(p, track, ref, None, out)
    done, before = len(fake_singer), ve.vocal_fingerprint(p, track)
    assert all("take" not in j for j in fake_singer)   # old results stay valid
    assert ve.sing_again(p, [p.lyrics.lines[0].id]) == ["dit is het refrein"]
    # the chorus that returns follows, the other line does not
    assert [ln.take for ln in p.lyrics.lines] == [1, 0, 1]
    assert ve.vocal_fingerprint(p, track) != before
    engine.sing(p, track, ref, None, out)
    new = fake_singer[done:]
    assert new and all(j["take"] == 1 and "refrein" in " ".join(j["lyrics"])
                       for j in new)
    # undo: the earlier take is still there
    for ln in p.lyrics.lines:
        ln.take = 0
    assert ve.vocal_fingerprint(p, track) == before
    count = len(fake_singer)
    engine.sing(p, track, ref, None, out)
    assert len(fake_singer) == count


def test_changed_words_are_noticed(workspace):
    """Same number of syllables, so the notes do not change."""
    from app.services import vocal_engine as ve
    p, track = _song([("ik zing een lied", 0, 4)])
    before = ve.vocal_fingerprint(p, track)
    p.lyrics.lines[0].text = "ik zing een zin"
    assert ve.vocal_fingerprint(p, track) != before


def test_sing_again_over_the_api_and_in_the_chat(client, workspace):
    from app.services import operation_applier as oa, project_repo
    p, _ = _song([("ik zing een lied", 0, 4), ("en nog een lied", 8, 4)])
    project_repo.save_project(p)
    url = f"/api/projects/{p.id}/lyrics/lines"
    r = client.post(f"{url}/{p.lyrics.lines[1].id}/sing-again")
    assert r.json() == {"lines": ["en nog een lied"]}
    assert client.post(f"{url}/nope/sing-again").status_code == 404
    p = project_repo.load_project(p.id)
    assert [ln.take for ln in p.lyrics.lines] == [0, 1]
    oa.op_sing_again(p, {"line": "Ik zing"})
    oa.op_sing_again(p, {"section": "Verse"})
    assert [ln.take for ln in p.lyrics.lines] == [2, 2]
    for bad in ({}, {"line": "bestaat niet"}):
        with pytest.raises(oa.OperationError):
            oa.op_sing_again(p, bad)


def test_stopping_ends_the_singing(client, workspace, monkeypatch):
    """A real process that would run for a minute, stopped by the API."""
    import sys
    import threading
    import time
    from types import SimpleNamespace

    assert client.post("/api/voice/singer/stop").json() == {"stopped": False}
    started = threading.Event()
    real = engine.subprocess.Popen

    def popen(_args, **kw):
        proc = real([sys.executable, "-c", "import time; time.sleep(60)"], **kw)
        started.set()
        return proc

    monkeypatch.setattr(engine, "subprocess", SimpleNamespace(
        Popen=popen, PIPE=engine.subprocess.PIPE))
    monkeypatch.setattr(engine, "python_exe", lambda: Path(sys.executable))
    seen: list[Exception] = []

    def work():
        try:
            engine.run_worker([{"out": str(workspace.root / "x.wav")}])
        except Exception as e:  # noqa: BLE001 - checked below
            seen.append(e)

    t = threading.Thread(target=work)
    began = time.monotonic()
    t.start()
    assert started.wait(20)
    assert client.post("/api/voice/singer/stop").json() == {"stopped": True}
    t.join(20)
    assert time.monotonic() - began < 30
    assert isinstance(seen[0], engine.SingerStopped)
    assert not client.get("/api/voice/singer/status").json()["rendering"]["active"]


def test_a_stopped_render_keeps_the_old_voice(client, workspace, fake_singer,
                                              monkeypatch):
    from app.services import project_repo, vocal_engine as ve
    monkeypatch.setattr(ve.Voice, "reference",
                        lambda self: (workspace.root / "ref.wav", None))
    write_wav(workspace.root / "ref.wav", np.zeros((RATE, 1), np.float32), RATE)
    p, _ = _song([("ik zing een lied", 0, 4)])
    project_repo.save_project(p)
    url = f"/api/projects/{p.id}/render/auto"
    first = client.post(url).json()
    assert first["changed"] and not first["stopped"], first
    stem = next(s for s in project_repo.load_project(p.id).stems)
    line = p.lyrics.lines[0].id
    client.post(f"/api/projects/{p.id}/lyrics/lines/{line}/sing-again")

    def stopped(*_a, **_k):
        raise engine.SingerStopped("stopped")
    monkeypatch.setattr(engine, "run_worker", stopped)
    r = client.post(url).json()
    assert r["stopped"] and r["vocals_pending"] and not r["errors"], r
    kept = next(s for s in project_repo.load_project(p.id).stems)
    assert kept.path == stem.path and (workspace.root / kept.path).exists()
    # playing the band reports that there is still something to sing
    assert client.post(url + "?vocals=false").json()["vocals_pending"]


# --- the melody a voice gets --------------------------------------------------

@pytest.mark.parametrize("bpm,bars", [(70, 8), (96, 8), (96, 4), (140, 8), (120, 2)])
def test_melodies_follow_the_words(bpm, bars):
    from app.services.lyric_text import line_stresses, line_syllables
    from app.services.music_gen import generate_vocal_melody
    lines = ["De straat is leeg, de lampen branden zacht",
             "Ik loop naar huis en denk aan wat je zei"]
    p = SongProject(title="t", bpm=bpm, key="G major")
    s = Section(name="Couplet", start_bar=0, length_bars=bars)
    p.sections = [s]
    p.lyrics.lines = [LyricsLine(section_id=s.id, text=t) for t in lines]
    notes = generate_vocal_melody(p, s, lines).note_events
    want = [x for t in lines for x in line_syllables(t)]
    assert [n.lyric_syllable for n in notes] == want
    stress = [x for t in lines for x in line_stresses(t, "nl")]
    size = [n.duration_beats for n in notes]
    strong = [d for d, x in zip(size, stress) if x]
    weak = [d for d, x in zip(size, stress) if not x]
    assert np.mean(strong) > 1.2 * np.mean(weak)
    ends = [n.start_beat + n.duration_beats for n in notes]
    # one voice, inside the section, and never silent for long
    assert all(b.start_beat >= e - 0.03 for e, b in zip(ends, notes[1:]))
    assert ends[-1] <= bars * 4
    gaps = [(b.start_beat - e) * 60 / bpm for e, b in zip(ends, notes[1:])]
    assert max(gaps) < 3.5
    assert max(abs(a.midi_note - b.midi_note)
               for a, b in zip(notes, notes[1:])) <= 7


def test_a_chorus_that_returns_has_the_same_tune():
    from app.services.music_gen import generate_vocal_melody
    p = SongProject(title="t", bpm=100, key="A minor")
    p.sections = [Section(name="Refrein", start_bar=0, length_bars=4, energy=.8),
                  Section(name="Refrein 2", start_bar=8, length_bars=4, energy=.9),
                  Section(name="Couplet", start_bar=4, length_bars=4, energy=.8)]
    a, b, c = ([(n.midi_note, n.start_beat, n.duration_beats) for n in
                generate_vocal_melody(p, s, ["Blijf nog even hier bij mij"]
                                      ).note_events] for s in p.sections)
    assert a == b != c


def test_punk_is_sung_with_force(workspace):
    """High in the voice, a chorus above the verse, held last notes and no
    four lines with the same course."""
    from app.services import vocal_sounds
    from app.services.music_gen import generate_vocal_melody
    from app.services.vocal_engine import vocal_fingerprint
    lines = ["De straat is leeg, de lampen branden zacht",
             "Ik loop naar huis en denk aan wat je zei"] * 2
    p = SongProject(title="t", bpm=174, key="E major", style="punk")
    p.sections = [
        Section(name=n, start_bar=i * 8, length_bars=8, energy=0.9)
        for i, n in enumerate(("Couplet", "Voorrefrein", "Refrein"))]
    p.lyrics.lines = [LyricsLine(section_id=s.id, text=t)
                      for s in p.sections for t in lines]
    track = Track(name="Zang", track_type="lead_vocal", vocal_genre="punk",
                  demo_voice="male")
    track.clips = [generate_vocal_melody(p, s, lines, loud=True, voice="male")
                   for s in p.sections]
    p.tracks = [track]
    verse, pre, chorus = ([n.midi_note for n in c.note_events]
                          for c in track.clips)
    assert np.median(chorus) >= np.median(verse) + 3
    assert np.median(pre) < np.median(chorus)
    for c in track.clips:
        size = [n.duration_beats for n in c.note_events]
        per = len(size) // 4
        assert size[per - 1] > 1.5 * np.median(size)
        assert c.note_events[-1].start_beat + size[-1] <= 32
        tunes = {tuple(np.diff([n.midi_note for n in
                                c.note_events[i * per:(i + 1) * per]]))
                 for i in range(4)}
        assert len(tunes) >= 3
    ref = workspace.root / "ref.wav"
    write_wav(ref, np.zeros((RATE, 1), np.float32), RATE)
    s = engine.setup_of(p, track, ref, "male")
    jobs = [engine.job_of(p, ph, 0, s) for ph in engine.phrases_of(p, track)]
    assert {j["mood"] for j in jobs} == {engine.MOODS["powerful"]}
    # one octave for the whole song, where a man has to give all he has
    assert all(j["octave"]["male"] == 0 for j in jobs)
    assert takes.octave_shift(jobs[0]["notes"], "male") == -12
    assert vocal_fingerprint(p, track).endswith(":loud")
    assert vocal_sounds.fitting_sound(p, track) == "punk"
    track.vocal_style = "soft"
    s = engine.setup_of(p, track, ref, "male")
    assert "octave" not in engine.job_of(p, engine.phrases_of(p, track)[0], 0, s)


@pytest.mark.parametrize("style", ["singalong", "levenslied"])
def test_a_singalong_is_belted_with_a_tune_that_returns(workspace, style):
    """A full voice like in rock, but lower, and easy to remember."""
    from app.services.music_gen import generate_vocal_melody
    from app.services.singer.styles import tune_kind
    lines = ["Schenk nog eens een glaasje in", "Morgen krijgt een nieuw begin",
             "Heel de straat die zingt vannacht", "Niemand die op morgen wacht"]
    p = SongProject(title="t", bpm=124, key="C major", style="meezinger")
    p.sections = [Section(name=n, start_bar=i * 8, length_bars=8, energy=0.9)
                  for i, n in enumerate(("Couplet", "Refrein"))]
    p.lyrics.lines = [LyricsLine(section_id=s.id, text=t)
                      for s in p.sections for t in lines]
    kind = tune_kind("sing", style)
    assert kind == "belted" and tune_kind("sing", "punk") == "shouted"
    assert not tune_kind("soft", style) and not tune_kind("sing", "pop")

    def tune(section, **how):
        return [n.midi_note for n in generate_vocal_melody(
            p, section, lines, voice="male", **how).note_events]
    verse, chorus = (tune(s, loud=kind) for s in p.sections)
    assert np.median(chorus) >= np.median(verse) + 3
    assert np.median(chorus) < np.median(tune(p.sections[1], loud="shouted"))
    assert chorus[-1] % 12 in (0, 4, 7)              # home
    # seven syllables a line: the first and third go the same way
    first, second, third = (np.array(chorus[i * 7:i * 7 + 7]) for i in range(3))
    assert np.abs(first - third).sum() <= np.abs(first - second).sum()
    track = Track(name="Zang", track_type="lead_vocal", vocal_genre=style,
                  demo_voice="male")
    track.clips = [generate_vocal_melody(p, s, lines, loud=kind, voice="male")
                   for s in p.sections]
    p.tracks = [track]
    ref = workspace.root / "ref.wav"
    write_wav(ref, np.zeros((RATE, 1), np.float32), RATE)
    s = engine.setup_of(p, track, ref, "male")
    assert s.octave["male"] == 0 and s.mood == engine.MOODS["powerful"]


def test_a_new_take_of_one_line_leaves_its_neighbours_alone(
        workspace, fake_singer, tmp_path, monkeypatch):
    """Two lines close together are sung in one go."""
    from app.services import vocal_engine as ve
    p, track = _song([("ik zing een lied", 0, 4), ("en nog een lied", 5, 4),
                      ("dat is het einde", 10, 5)])
    assert len(engine.phrases_of(p, track)) == 1
    ref = tmp_path / "ref.wav"
    write_wav(ref, np.zeros((RATE, 1), np.float32), RATE)
    engine.sing(p, track, ref, None, tmp_path / "a.wav")

    def other(jobs, **_k):              # recognisable: a constant
        for j in jobs:
            n = int((j["notes"][-1]["offset"] + 0.3) * engine.SAMPLE_RATE)
            write_wav(Path(j["out"]), np.full((n, 1), 0.3, np.float32),
                      engine.SAMPLE_RATE)
        return []
    monkeypatch.setattr(engine, "run_worker", other)
    ve.sing_again(p, [p.lyrics.lines[1].id])
    engine.sing(p, track, ref, None, tmp_path / "b.wav")
    (a, rate), (b, _) = (read_audio(tmp_path / f) for f in ("a.wav", "b.wav"))
    part = lambda x, s, e: x[int(s * rate):int(e * rate), 0]  # noqa: E731
    assert np.allclose(part(a, 0, 1.9), part(b, 0, 1.9), atol=1e-3)
    assert np.allclose(part(a, 5.0, 7.4), part(b, 5.0, 7.4), atol=1e-3)
    assert np.std(part(b, 2.6, 4.4)) < 1e-3 < abs(np.mean(part(b, 2.6, 4.4)))


@pytest.mark.parametrize("lang,line,want", [
    ("nl", "Blijf nog even hier bij mij vannacht", "10101" "0101"),
    ("nl", "De straat is leeg", "0101"),
    ("en", "Hello darkness my old friend", "0110011"),
    ("de", "Heute singe ich allein", "1010001"),
    ("fr", "Je marche dans la nuit", "010001"),
])
def test_stress_follows_speech(lang, line, want):
    from app.services.lyric_text import line_stresses, line_syllables
    got = line_stresses(line, lang)
    assert len(got) == len(line_syllables(line))
    assert "".join("1" if x else "0" for x in got) == want


@pytest.mark.parametrize("code,message", [
    ("gpu_memory", "full"), ("failed", "RuntimeError: already mapped")])
def test_a_waiting_singer_that_fails_starts_again(
        workspace, tmp_path, monkeypatch, code, message):
    """The second song in the same process fails; the user does not notice."""
    import sys

    (tmp_path / "worker").mkdir()
    (tmp_path / "worker" / "sing.py").write_text('''
import json, sys
from pathlib import Path
print("started", file=sys.stderr, flush=True)
for n, line in enumerate(sys.stdin):
    if n:
        print(json.dumps({"event": "error", "code": "CODE",
                          "message": "MESSAGE"}), flush=True)
        break
    for j in json.loads(Path(line.strip()).read_text())["jobs"]:
        if j["lyrics"] == ["too much"]:
            print(json.dumps({"event": "error", "code": "gpu_memory",
                              "message": "full"}), flush=True)
            sys.exit(1)
        Path(j["out"]).write_text("sung")
    print(json.dumps({"event": "finished"}), flush=True)
'''.replace("CODE", code).replace("MESSAGE", message), encoding="utf-8")
    monkeypatch.setattr(engine, "HERE", tmp_path)
    monkeypatch.setattr(engine, "python_exe", lambda: Path(sys.executable))
    monkeypatch.setattr(engine, "keep_loaded", True)

    def job(name, words="la"):
        return {"out": str(tmp_path / name), "raw": str(tmp_path / f"r{name}"),
                "lyrics": [words]}
    try:
        engine.run_worker([job("a.wav")])
        engine.run_worker([job("b.wav")])
        assert (tmp_path / "b.wav").exists()
        # a fresh one that also fails says why, without the internal mark
        engine.close_worker()
        with pytest.raises(engine.SingerError, match="^full$"):
            engine.run_worker([job("c.wav", "too much")])
    finally:
        engine.close_worker()
