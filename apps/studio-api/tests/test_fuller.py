"""One step to a fuller song: what it does, what it leaves alone."""
import mido
import numpy as np
import pytest

from app.models.song import (Clip, InstrumentConfig, NoteEvent, Section,
                             SongProject, Track)
from app.services import fuller, performance
from app.services.render import levels, soundfont_renderer
from app.services.render.effects import glue, loudness

RATE = 44100


def _notes(*notes):
    return [NoteEvent(midi_note=m, start_beat=s, duration_beats=d, velocity=90)
            for m, s, d in notes]


def _song(style="pop", keys_program=4) -> SongProject:
    """Verse and chorus over C and G, everything typed in on the beat."""
    sections = [Section(name="Verse", start_bar=0, length_bars=2, energy=0.5),
                Section(name="Chorus", start_bar=2, length_bars=2, energy=0.9)]

    def part(name, kind, per_bar, **kw):
        clips = [Clip(section_id=s.id, clip_type="midi", start_beat=s.start_bar * 4,
                      duration_beats=8, note_events=_notes(
                          *[(m, b * 4 + at, d) for b in range(2)
                            for m, at, d in per_bar[b]])) for s in sections]
        return Track(name=name, track_type=kind, clips=clips, **kw)
    c, g = (60, 64, 67), (59, 62, 67)
    return SongProject(title="Paper Boats", style=style, bpm=100, sections=sections, tracks=[
        part("Drums", "drums", [[(36, 0, .5), (38, 1, .5), (36, 2, .5), (38, 3, .5)]] * 2,
             instrument_config=InstrumentConfig(is_drum_kit=True, synth_patch="drum_kit")),
        part("Bass", "bass", [[(36, 0, 1.8), (36, 2, 1.8)], [(43, 0, 1.8), (43, 2, 1.8)]]),
        part("Keys", "keys", [[(m, 0, 3.8) for m in c], [(m, 0, 3.8) for m in g]],
             instrument_config=InstrumentConfig(program=keys_program)),
        part("Tune", "synth", [[(72, 0, 2), (74, 2, 2)], [(71, 0, 4)]]),
    ])


@pytest.fixture(autouse=True)
def _own_workspace(workspace):
    from app.services import preferences
    preferences.reset()
    yield
    preferences.reset()


def _what(done):
    return [d["what"] for d in done]


def _track(song, name):
    return next(t for t in song.tracks if t.name == name)


# --- playing -----------------------------------------------------------------

def test_as_written_stays_as_written():
    song = _song()
    p = performance.perform(song, _track(song, "Bass"))
    assert [n.start for n in p.notes] == [0, 2, 4, 6, 8, 10, 12, 14]
    assert not p.controls


def test_a_player_drifts_a_little_and_the_same_every_time():
    song = _song()
    song.mix_settings.feel = "natural"
    before = song.model_dump_json()
    bass = _track(song, "Bass")
    one, again = (performance.perform(song, bass) for _ in range(2))
    assert one.notes == again.notes
    second = performance.perform(song, bass, take=1)
    ms = [(n.start - w) * 600 for n, w in zip(one.notes, range(0, 16, 2))]
    assert any(abs(x) > 0.5 for x in ms) and max(map(abs, ms)) < 40
    assert [n.start for n in second.notes] != [n.start for n in one.notes]
    assert song.model_dump_json() == before          # the score is untouched


def test_notes_join_but_never_run_into_the_same_key():
    song = _song()
    song.mix_settings.feel = "natural"
    notes = performance.perform(song, _track(song, "Bass")).notes
    for a, b in zip(notes, notes[1:]):
        gap = b.start - (a.start + a.dur)
        assert gap > 0 if a.midi == b.midi else gap < 0.15


def test_the_pedal_goes_up_when_the_harmony_changes():
    song = _song()
    song.mix_settings.feel = "natural"
    keys = _track(song, "Keys")
    pedal = [(b, v) for b, c, v in performance.perform(song, keys).controls if c == 64]
    assert pedal and pedal[-1][1] == 0
    assert any(4 <= b < 4.2 and v == 0 for b, v in pedal)
    keys.instrument_config.program = 16              # an organ has none
    assert not performance.perform(song, keys).controls


def test_long_notes_swell_and_an_instrument_without_pedal_holds_them():
    song = _song()
    song.mix_settings.feel = "natural"
    swell = [v for _, c, v in performance.perform(song, _track(song, "Tune")).controls
             if c == 11]
    assert max(swell) - min(swell) > 20
    p = performance.Performance([performance.Note(0, 1, 60, 90)],
                                [(0.1, 64, 127), (3.0, 64, 0)])
    assert performance.with_pedal(p)[0].dur == 3.0


def test_only_the_sound_is_played_the_exported_notes_are_as_written(tmp_path):
    from app.services import midi_export
    song = _song()
    song.mix_settings.feel = "loose"
    keys = _track(song, "Keys")
    midi_export.played_midi(song, keys, tmp_path / "a.mid", take=1)
    kinds = {m.type for t in mido.MidiFile(tmp_path / "a.mid").tracks for m in t}
    assert {"control_change", "pitchwheel", "note_on"} <= kinds
    written = midi_export._track_to_midi(song, keys)
    assert not {m.type for m in written} & {"control_change", "pitchwheel"}


# --- levels ------------------------------------------------------------------

def _tone(level):
    t = np.arange(RATE * 3) / RATE
    return np.repeat((level * np.sin(2 * np.pi * 330 * t))[:, None], 2, 1).astype(np.float32)


def test_loud_and_soft_instruments_become_equally_loud():
    soft, loud = (loudness(levels.even_out(_tone(x), RATE, "keys"), RATE)
                  for x in (0.01, 0.8))
    assert abs(soft - loud) < 0.5
    silence = np.zeros((RATE, 2), np.float32)
    assert not levels.even_out(silence, RATE, "keys").any()


def test_two_takes_make_it_wide_but_mono_keeps_both():
    a, b = _tone(0.2), np.roll(_tone(0.2), 300, axis=0)
    out = levels.left_and_right(a, b)
    assert np.abs(out[:, 0] - out[:, 1]).max() > 0.01
    assert np.std(out.mean(1)) > 0.05


def test_glue_tames_what_is_too_loud():
    out = glue(_tone(1.5), RATE)
    assert np.abs(out).max() < 1.15 and np.isfinite(out).all()


# --- the whole step ----------------------------------------------------------

def test_a_plain_song_gets_everything_and_twice_is_the_same():
    song = _song()
    done = fuller.make_fuller(song)
    assert {"join", "double", "bed", "feel", "mix", "glue", "ending"} <= set(_what(done))
    assert song.mix_settings.leveled and song.mix_settings.feel == "natural"
    assert _track(song, "Tune").double and _track(song, "Tune").pan == 0
    assert not _track(song, "Drums").double
    assert fuller.in_words(done)
    once = song.model_dump(mode="json")
    fuller.make_fuller(song)
    again = song.model_dump(mode="json")

    def shape(d):
        return [(t["name"], t["volume"], t["pan"], t["double"] if "double" in t else 0,
                 [(n["midi_note"], n["start_beat"], n["duration_beats"])
                  for c in t["clips"] for n in c["note_events"]]) for t in d["tracks"]]
    assert shape(once) == shape(again)


def test_the_warm_layer_plays_the_chords_of_the_chorus_and_follows_them():
    song = _song()
    fuller.make_fuller(song)
    bed = _track(song, fuller.BED)
    assert [c.start_beat for c in bed.clips] == [8]
    tones = {n.midi_note % 12 for n in bed.clips[0].note_events}
    assert tones == {0, 4, 7, 11, 2}
    for c in _track(song, "Keys").clips:
        for n in c.note_events:
            n.midi_note += 5                          # to another key
    fuller.follow_changes(song)
    assert {n.midi_note % 12 for n in bed.clips[0].note_events} == {5, 9, 0, 4, 7}


def test_what_the_music_does_not_ask_for_is_left_out():
    jazz = _song("jazz")
    assert not {"double", "bed"} & set(_what(fuller.make_fuller(jazz)))
    assert jazz.mix_settings.feel == "loose"
    wave = _song("synthwave")
    assert "feel_tight" in _what(fuller.make_fuller(wave))
    assert _track(wave, "Drums").instrument_config.synth_patch == "drum_kit"
    piano = _song(keys_program=0)
    fuller.make_fuller(piano)
    assert not _track(piano, "Keys").double


def test_sheet_music_gets_no_extra_notes(monkeypatch):
    monkeypatch.setattr(fuller, "from_score", lambda p: True)
    song = _song()
    before = [n.model_dump() for t in song.tracks for c in t.clips for n in c.note_events]
    fuller.make_fuller(song)
    assert before == [n.model_dump() for t in song.tracks for c in t.clips
                      for n in c.note_events]


def test_recorded_sounds_replace_computer_ones(monkeypatch):
    from types import SimpleNamespace
    from app.services import asset_repo, capabilities, sf2_parser
    font = SimpleNamespace(id="f1", original_path="x.sf2", is_missing=False)
    monkeypatch.setattr(capabilities, "fluidsynth_path", lambda: "fluidsynth")
    monkeypatch.setattr(asset_repo, "get_asset", lambda i: None)
    monkeypatch.setattr(sf2_parser, "get_preset_inventory", lambda *a: {"presets": []})
    monkeypatch.setattr(sf2_parser, "_quality", lambda *a: 3)
    monkeypatch.setattr(sf2_parser, "find_best_soundfont", lambda kind, family: (
        font, {"bank": 0, "program": 5, "name": "Nice"}))
    song = _song()
    done = fuller._recorded_sounds(song)
    assert {"what": "sound", "track": "Drums", "sound": "Nice"} in done
    cfg = _track(song, "Drums").instrument_config
    assert cfg.soundfont_asset_id == "f1" and not cfg.synth_patch and cfg.is_drum_kit
    assert any(d["track"] == "Tune" for d in done)     # no synth in a pop band
    assert not fuller._recorded_sounds(_song("chiptune pop"))


def test_songs_from_before_keep_their_rendered_sound():
    song = _song()
    keys = _track(song, "Keys")
    old = soundfont_renderer.track_fingerprint(song, keys)
    assert "double" not in keys.model_dump_json() and "made_by" not in keys.model_dump_json()
    song.mix_settings.glue = True                     # only the master
    assert soundfont_renderer.track_fingerprint(song, keys) == old
    song.mix_settings.feel = "natural"
    felt = soundfont_renderer.track_fingerprint(song, keys)
    song.mix_settings.leveled = True
    assert len({old, felt, soundfont_renderer.track_fingerprint(song, keys)}) == 3


def test_a_voice_need_not_sing_again_for_the_way_the_band_plays():
    song = _song()
    voice = Track(name="Voice", track_type="lead_vocal",
                  clips=[Clip(clip_type="midi", start_beat=0, duration_beats=4,
                              note_events=_notes((64, 0, 4)))])
    song.tracks.append(voice)
    old = soundfont_renderer.track_fingerprint(song, voice)
    song.mix_settings.feel, song.mix_settings.leveled = "natural", True
    assert soundfont_renderer.track_fingerprint(song, voice) == old


def test_rendered_with_the_built_in_sounds(workspace):
    song = _song()
    fuller.make_fuller(song)
    for t in song.tracks:
        if not t.instrument_config.synth_patch:
            from app.services.render.synth_engine import default_patch
            t.instrument_config = InstrumentConfig(synth_patch=default_patch(t.track_type))
    result = soundfont_renderer.render_instrument_stems(song)
    assert not result["errors"] and len(song.stems) == 5
    from app.services.audio_io import read_audio
    heard = {}
    for s in song.stems:
        data, _ = read_audio(workspace.root / s.path)
        heard[next(t.name for t in song.tracks if t.id == s.track_id)] = data
    assert np.abs(heard["Tune"][:, 0] - heard["Tune"][:, 1]).max() > 0.01
    assert abs(loudness(heard["Keys"], RATE) - loudness(heard["Bass"], RATE)) < 2


# --- through the API and by the AI -------------------------------------------

def test_api_tells_what_it_did_and_saves_it(client):
    from app.services import project_repo
    song = project_repo.save_project(_song())
    revision = project_repo.external_revision(song.id)
    r = client.post(f"/api/projects/{song.id}/fuller")
    assert r.status_code == 200 and "mix" in _what(r.json()["done"])
    assert project_repo.load_project(song.id).mix_settings.fuller == fuller.VERSION
    assert project_repo.external_revision(song.id) != revision
    assert client.post("/api/projects/nope/fuller").status_code == 404


def test_every_step_can_be_told():
    import re
    from pathlib import Path
    texts = Path(__file__).parents[2] / "studio-ui/src/i18n"
    for lang in ("en", "nl", "fr", "de"):
        block = (texts / f"{lang}.ts").read_text(encoding="utf-8").split("did: {", 1)[1]
        keys = set(re.findall(r"(\w+): '", block.split("},", 1)[0]))
        assert set(fuller._WORDS) == keys, lang


def test_the_ai_can_ask_for_it_and_for_its_parts():
    from app.models.operations import ChatOperation
    from app.services import song_view
    from app.services.operation_applier import apply_operations
    song = _song()

    def do(op, **params):
        return apply_operations(song, [ChatOperation(op_type=op, params=params)])[0]
    assert do("make_fuller").applied
    assert do("update_mix", feel="loose", glue=False).applied
    assert song.mix_settings.feel == "loose" and not song.mix_settings.glue
    assert do("update_track", track="Bass", double=True).applied
    assert _track(song, "Bass").double
    assert do("update_track", track="Drums", double=True).applied is False
    assert do("update_mix", feel="drunk").applied is False
    assert "made_fuller" in str(song_view.overview(song))
