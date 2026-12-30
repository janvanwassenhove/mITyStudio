"""How the band sounds: fitting instruments, one room, no crackling."""
import numpy as np
import soundfile as sf

from app.models.song import Effect, SongProject, StemRef, Track
from app.services import mixing, sf2_parser
from app.services.render.effects import limit, loudness

RATE = 44100


def test_limiter_keeps_peaks_down_without_touching_the_rest():
    t = np.arange(RATE * 3) / RATE
    x = np.stack([0.3 * np.sin(2 * np.pi * 220 * t)] * 2, 1).astype(np.float32)
    x[RATE:RATE + 200] *= 6
    y = limit(x, RATE, 0.94)
    assert np.abs(y).max() <= 0.94 + 1e-6
    assert np.allclose(y[:RATE // 2], x[:RATE // 2], atol=1e-4)
    assert np.allclose(y[-RATE // 2:], x[-RATE // 2:], atol=2e-3)


def test_loudness_follows_the_standard():
    t = np.arange(RATE * 5) / RATE
    x = np.stack([np.sin(2 * np.pi * 997 * t)] * 2, 1)
    assert abs(loudness(x, RATE)) < 0.5          # BS.1770: 0 dB
    assert abs(loudness(x * 0.1, RATE) + 20) < 0.5
    assert loudness(np.zeros((RATE, 2)), RATE) == -70


def test_a_genre_gets_its_own_instruments(monkeypatch):
    class Asset:
        def __init__(self, name, size):
            self.id = self.filename = name
            self.original_path = name
            self.extension = name[-4:]
            self.file_size = size
    gm = {0: "Grand Piano", 21: "Accordion", 26: "Jazz Guitar", 27: "Clean Guitar",
          29: "Overdrive Guitar", 30: "Distortion Guitar",
          32: "Acoustic Bass", 33: "Fingered Bass", 34: "Picked Bass"}
    full = [{"bank": 0, "program": i, "name": gm.get(i, f"Sound {i}")}
            for i in range(120)] + [
        {"bank": 128, "program": p, "name": n}
        for p, n in ((0, "Standard"), (16, "Power"), (32, "Jazz"))]
    fonts = {"good.sf3": full, "tiny.sf2": full,
             "heavy.sf2": [{"bank": 0, "program": 30,
                            "name": "Distortion Guitar"}]}
    sizes = {"good.sf3": 40_000_000, "tiny.sf2": 300_000,
             "heavy.sf2": 9_000_000}
    from app.services import asset_repo
    monkeypatch.setattr(asset_repo, "list_assets",
                        lambda *a, **k: [Asset(n, sizes[n]) for n in fonts])
    monkeypatch.setattr(sf2_parser, "get_preset_inventory",
                        lambda i, p: {"presets": fonts[i]})

    def pick(kind, family):
        asset, preset = sf2_parser.find_best_soundfont(kind, family)
        return asset.filename, preset["name"]
    assert pick("guitar", "jazz") == ("good.sf3", "Jazz Guitar")
    assert pick("guitar", "pop") == ("good.sf3", "Clean Guitar")
    assert pick("guitar", "rock") == ("good.sf3", "Overdrive Guitar")
    assert pick("bass", "jazz") == ("good.sf3", "Acoustic Bass")
    assert pick("keys", "pop") == ("good.sf3", "Grand Piano")
    # no word for "keys" in its name, and still the one that belongs there
    assert pick("keys", "schlager") == ("good.sf3", "Accordion")
    assert pick("drums", "rock") == ("good.sf3", "Power")
    assert pick("drums", "") == ("good.sf3", "Standard")


def test_the_band_shares_one_room():
    p = SongProject(title="x", style="pop", tracks=[
        Track(name=k, track_type=k)
        for k in ("drums", "bass", "keys", "guitar", "lead_vocal")])
    mixing.apply_default_mix(p)
    rooms = {t.track_type: [e.params["decay"] for e in t.effects.effects
                            if e.effect_type == "reverb"] for t in p.tracks}
    assert rooms["bass"] == []
    assert rooms["drums"] == rooms["keys"] == rooms["guitar"] != []
    before = [len(t.effects.effects) for t in p.tracks]
    mixing.apply_default_mix(p)                      # not twice
    assert [len(t.effects.effects) for t in p.tracks] == before


def test_the_studio_plays_a_track_with_its_effects(client, workspace):
    from app.services import project_repo
    track = Track(name="Zang", track_type="lead_vocal")
    p = SongProject(title="x", tracks=[track])
    rel = f"stems/{p.id}/{track.id}.wav"
    path = workspace.root / rel
    path.parent.mkdir(parents=True, exist_ok=True)
    x = 0.2 * np.sin(2 * np.pi * 300 * np.arange(RATE) / RATE)
    sf.write(path, np.stack([x, x], 1), RATE)
    p.stems = [StemRef(track_id=track.id, stem_type="vocal", path=rel)]
    project_repo.save_project(p)
    url = f"/api/projects/{p.id}/stems/{track.id}/file"
    dry = client.get(url).content
    assert client.get(url + "?effects=true").content == dry

    p = project_repo.load_project(p.id)
    p.tracks[0].effects.effects = [
        Effect(effect_type="gain", params={"gain_db": -6.0})]
    project_repo.save_project(p)
    r = client.get(url + "?effects=true")
    assert r.status_code == 200 and r.content != dry
    assert client.get(url).content == dry            # the original stays
    assert client.get(url + "?effects=true").content == r.content
    assert "no-cache" in r.headers["cache-control"]


def test_everyone_in_the_band_plays_something_else():
    from app.models.song import Section
    from app.services.music_gen import generate_chords
    for style in ("pop", "rock", "jazz", "funk", "folk", "reggae"):
        p = SongProject(id="band", title="x", style=style, bpm=110,
                        key="G major")
        s = Section(name="Chorus", start_bar=0, length_bars=4, energy=0.8)
        p.sections.append(s)
        parts = {k: tuple((round(n.start_beat), n.midi_note) for n in
                          generate_chords(p, s, k).note_events)
                 for k in ("keys", "guitar", "strings", "brass")}
        assert len(set(parts.values())) >= 3, style
        assert parts["keys"] != parts["guitar"] or style in ("funk",), style


def test_jazz_swings():
    """Ding, ding-a-ding: a shuffle on every beat is what a rock band plays."""
    from app.models.song import Section
    from app.services import music_gen as mg
    p = SongProject(title="x", style="jazz", bpm=120, key="F major")
    s = Section(name="Chorus", start_bar=0, length_bars=8, energy=0.9)
    p.sections.append(s)
    drums = mg.generate_drums(p, s).note_events
    assert sum(n.midi_note == mg.RIDE for n in drums) == 8 * 6
    skips = {round(n.start_beat * 3) / 3 % 4 for n in drums
             if n.midi_note == mg.RIDE and abs(n.start_beat % 1 - 0.67) < 0.1}
    assert {round(x, 1) for x in skips} == {1.7, 3.7}
    # soft: no backbeat, no hammering
    assert max(n.velocity for n in drums if n.midi_note == mg.KICK) < 100
    assert not any(n.midi_note == mg.SNARE and n.velocity > 100 for n in drums)
    # the piano leaves room instead of holding every bar
    piano = mg.generate_chords(p, s, "keys").note_events
    assert max(n.duration_beats for n in piano) <= 1.3


def _voice(seconds: int = 6, rate: int = 44100) -> np.ndarray:
    """Something like singing: harmonics, syllables, about -16 dB."""
    t = np.arange(seconds * rate) / rate
    x = sum(np.sin(2 * np.pi * 180 * k * t) / k ** 1.2 for k in range(1, 25))
    x = x * (0.25 + 0.75 * np.abs(np.sin(2 * np.pi * 1.8 * t)))
    x = np.stack([x, x], 1).astype(np.float32)
    return x * 10 ** ((-16 - loudness(x, rate)) / 20)


def test_every_vocal_sound_is_as_loud_as_the_voice_or_louder():
    """In 1.5 the effects made the voice softer than the band."""
    from app.models.song import EffectChain
    from app.services import vocal_sounds as vs
    from app.services.render.effects import apply_effect_chain
    p, voice = SongProject(title="x", bpm=100), _voice()
    out = {}
    for sound in vs.SOUNDS:
        x, _ = apply_effect_chain(voice, 44100, EffectChain(
            effects=vs.effects_of(p, sound)))
        out[sound] = loudness(x, 44100)
    assert min(out.values()) > -16.5, out
    assert max(out.values()) - min(out.values()) < 3, out


def test_the_instruments_step_back_for_a_voice(workspace, monkeypatch):
    from app.services import preferences
    # nothing learned yet, whatever ran before this
    monkeypatch.setattr(preferences, "_cache", None)
    p = SongProject(title="x", style="pop")
    keys = Track(name="Keys", track_type="keys")
    p.tracks.append(keys)
    mixing.apply_default_mix(p)
    alone = keys.volume
    p.tracks.append(Track(name="Zang", track_type="lead_vocal"))
    mixing.apply_default_mix(p)
    assert abs(keys.volume / alone - mixing.duck(p, "keys")) < 0.01
    assert mixing.duck(p, "keys") < 0.85
    # saving such a song again and again does not teach a softer piano
    from app.models.song import Clip, NoteEvent
    keys.clips.append(Clip(section_id="", start_beat=0, duration_beats=4,
                           note_events=[NoteEvent(midi_note=60, start_beat=0,
                                                  duration_beats=1)]))
    for _ in range(20):
        preferences.observe(p)
        mixing.apply_default_mix(p)
    assert abs(keys.volume / alone - mixing.duck(p, "keys")) < 0.02


def test_one_peak_does_not_turn_a_track_down(workspace):
    from app.services.render.stem_effects import track_audio
    x = _voice()
    x[44100:44130] *= 3
    f = workspace.stems_dir / "v.wav"
    sf.write(f, x, 44100, subtype="FLOAT")
    t = Track(name="v", track_type="lead_vocal")
    t.effects.effects.append(Effect(effect_type="gain",
                                    params={"gain_db": 3.0}))
    p = SongProject(title="x", tracks=[t])
    heard, _ = track_audio(p, t, StemRef(
        track_id=t.id, stem_type="vocal",
        path=f.relative_to(workspace.root).as_posix()))
    assert np.abs(heard).max() <= 1.0
    assert loudness(heard, 44100) > loudness(x, 44100) + 1
