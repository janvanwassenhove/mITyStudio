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
    gm = {0: "Grand Piano", 26: "Jazz Guitar", 27: "Clean Guitar",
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
