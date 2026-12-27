"""The band that plays the written parts (services/live_band.py). The model
itself needs a graphics card; here a stand-in plays."""
from pathlib import Path

import numpy as np
import pytest
import soundfile as sf

from app.config import get_config
from app.models.operations import ChatOperation
from app.models.song import (Clip, NoteEvent, Section, SongProject, StemRef,
                             Track)
from app.services import live_band as lb
from app.services import mix_export, playback_manifest, project_repo
from app.services.operation_applier import apply_operations
from app.services.singer import engine, takes

RATE = 44100


@pytest.fixture
def song(workspace, monkeypatch):
    """Keys (440 Hz), a lead voice, a band; and a model that plays 220 Hz."""
    monkeypatch.setattr(lb.singer, "available", lambda: True)
    p = SongProject(id="bandsong", title="x", style="jazz", bpm=120)
    s = Section(name="Chorus", start_bar=0, length_bars=4)
    p.sections.append(s)
    keys = Track(name="Keys", track_type="keys", clips=[Clip(
        section_id=s.id, start_beat=0, duration_beats=16,
        note_events=[NoteEvent(midi_note=69, start_beat=0,
                               duration_beats=16)])])
    p.tracks.append(keys)
    n = int(p.duration_seconds() * RATE)
    tone = 0.2 * np.sin(2 * np.pi * 440 * np.arange(n) / RATE)
    path = get_config().stems_dir / p.id / "keys.wav"
    path.parent.mkdir(parents=True, exist_ok=True)
    sf.write(path, np.stack([tone, tone], 1), RATE)
    p.stems.append(StemRef(
        track_id=keys.id, stem_type="instrument",
        path=path.relative_to(get_config().root).as_posix()))
    lb.add(p)
    jobs: list[dict] = []

    def play(todo, **_):
        for j in todo:
            jobs.append(j)
            assert Path(j["band"]).exists()
            w = 0.8 * np.sin(2 * np.pi * 220 * np.arange(n) / RATE)
            sf.write(j["out"], np.stack([w, w], 1), RATE)
        return []
    monkeypatch.setattr(engine, "run_worker", play)
    project_repo.save_project(p)
    return p, keys, jobs


def _pitch(x: np.ndarray) -> float:
    mono = x[RATE:3 * RATE].mean(1)
    return float(np.argmax(np.abs(np.fft.rfft(mono)))) * RATE / len(mono)


def _mix(p):
    return mix_export.mixdown(p, mix_export.ExportJob(project_id=p.id))


def test_the_band_takes_the_place_of_the_instruments(song):
    p, keys, jobs = song
    assert abs(_pitch(_mix(p)) - 440) < 2       # nothing played yet
    assert lb.needs_render(p)
    r = lb.render(p)
    assert r["rendered"] and not r["errors"], r
    assert lb.replaced(p) == {keys.id}
    assert abs(_pitch(_mix(p)) - 220) < 2
    assert "jazz" in jobs[0]["words"] and "no vocals" in jobs[0]["words"]
    # muted, or while an instrument is soloed: the written parts
    band = lb.band_track(p)
    band.mute = True
    assert abs(_pitch(_mix(p)) - 440) < 2
    band.mute, keys.solo = False, True
    assert abs(_pitch(_mix(p)) - 440) < 2


def test_a_recording_of_an_older_song_is_not_heard(song):
    p, keys, jobs = song
    lb.render(p)
    assert any(s["stem_type"] == "band"
               for s in playback_manifest.build_manifest(p)["stems"])
    note = keys.clips[0].note_events[0]
    note.midi_note = 60
    assert lb.needs_render(p) and not lb.is_fresh(p)
    assert not any(s["stem_type"] == "band"
                   for s in playback_manifest.build_manifest(p)["stems"])
    assert abs(_pitch(_mix(p)) - 440) < 2
    lb.render(p)
    # undo brings the first recording back without playing again
    note.midi_note = 69
    assert lb.render(p)["rendered"] and len(jobs) == 2
    # levels of the separate instruments do not cost a new recording
    keys.volume = 0.4
    assert not lb.needs_render(p)


def test_playing_never_waits_for_the_band(song, monkeypatch):
    p, _keys, jobs = song
    monkeypatch.setattr(mix_export.soundfont_renderer,
                        "render_instrument_stems",
                        lambda _p: {"warnings": [], "errors": []})
    job = mix_export.ExportJob(project_id=p.id)
    assert mix_export.ensure_stems(p, job, vocals=False) and not jobs
    assert not mix_export.ensure_stems(p, job) and len(jobs) == 1
    assert not mix_export.ensure_stems(p, job, vocals=False)


def test_a_failure_or_a_stop_leaves_the_instruments(song, monkeypatch):
    p, _keys, _jobs = song

    def fail(*_a, **_k):
        raise engine.SingerError("no memory")
    monkeypatch.setattr(engine, "run_worker", fail)
    assert "no memory" in lb.render(p)["errors"][0]

    def stop(*_a, **_k):
        raise engine.SingerStopped("stopped")
    monkeypatch.setattr(engine, "run_worker", stop)
    assert lb.render(p)["stopped"]
    assert abs(_pitch(_mix(p)) - 440) < 2
    assert not list((get_config().analysis_cache_dir / "band")
                    .glob("*.score.wav"))


def test_the_recording_is_as_loud_as_the_parts(song):
    from app.services.render.effects import loudness
    p, _keys, _jobs = song
    before = lb.score(p)[1]
    lb.render(p)
    stem = next(s for s in p.stems if s.stem_type == "band")
    data, _ = sf.read(get_config().root / stem.path, always_2d=True)
    assert abs(loudness(data.astype("f4"), RATE) - before) < 1


def test_the_band_stays_under_a_voice(song):
    """Without playing again: only the level changes."""
    from app.services.render.effects import loudness
    p, _keys, jobs = song
    lb.render(p)
    p.tracks.append(Track(name="Zang", track_type="lead_vocal"))
    assert lb.needs_render(p)
    lb.render(p)
    stem = next(s for s in p.stems if s.stem_type == "band")
    data, _ = sf.read(get_config().root / stem.path, always_2d=True)
    assert loudness(data.astype("f4"), RATE) < lb.UNDER_A_VOICE + 0.5
    assert len(jobs) == 1 and not lb.needs_render(p)


def test_the_song_ends_as_written(song):
    p, keys, _jobs = song
    keys.clips[0].fade_out_seconds = 2.0
    lb.render(p)
    stem = next(s for s in p.stems if s.stem_type == "band")
    data, _ = sf.read(get_config().root / stem.path)
    assert np.abs(data[-2000:]).max() < 0.1 * np.abs(data[RATE:2 * RATE]).max()


def test_chat_turns_the_band_on_and_off(song, monkeypatch):
    p, _keys, _jobs = song

    def do(**params):
        return apply_operations(p, [ChatOperation(op_type="play_with_band",
                                                  params=params)])[0]
    assert do(on=True, sound="small  acoustic", again=True).applied
    band = lb.band_track(p)
    assert (band.band_words, band.band_take) == ("small acoustic", 1)
    assert "small acoustic" in lb.words_for(p, band)
    assert do(on=False).applied and lb.band_track(p) is None
    # through "add a track" too, and never two of them
    for _ in range(2):
        assert apply_operations(p, [ChatOperation(
            op_type="add_track", params={"track_type": "band"})])[0].applied
    assert sum(t.track_type == "band" for t in p.tracks) == 1
    monkeypatch.setattr(lb.singer, "available", lambda: False)
    assert "Voices" in do(on=True).error


def test_hearing_whether_the_band_follows():
    rng = np.random.default_rng(1)
    chroma, beat = rng.random((12, 900)) ** 4, rng.random(900) ** 6
    chroma = np.repeat(chroma[:, ::90], 90, 1)
    same = takes.follows(chroma, beat, chroma + 0.05, beat)
    assert same["good"] and same["late_ms"] == 0
    assert takes.follows(chroma, beat, chroma, np.roll(beat, 5)
                         )["late_ms"] > 60
    assert not takes.follows(chroma, beat, chroma, np.roll(beat, 5))["good"]
    assert not takes.follows(chroma, beat, np.roll(chroma, 6, 0), beat)["good"]


def test_rap_is_spoken_where_someone_talks():
    notes = [{"pitch": 57}]
    assert 57 + takes.octave_shift(notes, "male") == 57
    assert 57 + takes.octave_shift(notes, "male", spoken=True) == 45


def test_a_band_comes_by_itself_only_where_it_sounds_right(monkeypatch):
    monkeypatch.setattr(lb.singer, "available", lambda: True)
    rock, jazz = (SongProject(title="x", style=s) for s in ("rock", "jazz"))
    assert lb.info(rock) == {"can_play": True, "suits_genre": True,
                             "plays_now": False}
    assert lb.info(jazz)["can_play"] and not lb.info(jazz)["suits_genre"]
    monkeypatch.setattr(lb.singer, "available", lambda: False)
    assert not lb.suits(rock)


def test_a_dull_recording_is_opened_up():
    rng = np.random.default_rng(2)
    noise = rng.standard_normal((RATE * 2, 2)).astype("f4") * 0.1
    spec = np.fft.rfft(noise, axis=0)
    freqs = np.fft.rfftfreq(len(noise), 1 / RATE)[:, None]
    dull = np.fft.irfft(spec / (1 + (freqs / 200) ** 2), len(noise), 0)

    def high(x):
        p = np.abs(np.fft.rfft(x[:, 0])) ** 2
        return 10 * np.log10(p[freqs[:, 0] > 2000].sum() / p.sum())
    better = lb.open_up(dull.astype("f4"))
    assert 3 < high(better) - high(dull) <= 20
    assert better.shape == dull.shape and np.isfinite(better).all()


def test_a_new_rock_song_comes_with_a_band(client, monkeypatch):
    from tests.test_projects import make_project
    from tests.test_song_pipeline import _wait_done
    monkeypatch.setattr(lb.singer, "available", lambda: True)
    for prompt, wanted in (("rock instrumental", 1), ("jazz instrumental", 0)):
        p = make_project(client)
        r = client.post(f"/api/projects/{p['id']}/generate-song",
                        json={"prompt": prompt})
        job = _wait_done(client, p["id"], r.json()["job_id"], timeout=60)
        assert job["status"] == "done", job.get("error")
        song = project_repo.load_project(p["id"])
        assert sum(t.track_type == "band" for t in song.tracks) == wanted
        assert len(lb.players(song)) >= 3       # the parts are all there
