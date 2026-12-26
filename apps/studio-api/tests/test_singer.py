"""The singing voice: cutting songs into phrases, choosing the best take, the
12 seconds of a voice it listens to, and the installer. The model itself needs
a graphics card and is checked by hand (docs/singing-quality.md)."""
from __future__ import annotations

import hashlib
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


# --- choosing a take ---------------------------------------------------------

def test_words_decide_which_take_wins():
    assert takes.compare_words("Ik zing, voor jou!", "ik zing voor jou") == (0, 0)
    assert takes.compare_words("ik zing", "") == (1.0, 2)
    # one word swallowed: sing it again
    wer, dropped = takes.compare_words("morgen is er tijd om weg te gaan",
                                       "Morgen is tijd om weg te gaan.")
    assert dropped == 1 and not takes.good_enough(wer, 30, 0.1, dropped)
    # the same sound in another spelling is not a mistake
    wer, dropped = takes.compare_words("de straat is leeg", "De straat is leek.")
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
