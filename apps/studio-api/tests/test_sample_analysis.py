"""Phase 8: sample analysis + search."""
from __future__ import annotations

import numpy as np
import soundfile as sf


def write_tone(path, seconds=1.0, freq=440.0, rate=22050, amp=0.5):
    t = np.linspace(0, seconds, int(seconds * rate), endpoint=False)
    sf.write(str(path), (amp * np.sin(2 * np.pi * freq * t)).astype(np.float32), rate)


def test_analyse_sample(client, workspace):
    write_tone(workspace.samples_dir / "pad 1 - 120 BPM - Am.wav", seconds=2.0)
    client.post("/api/assets/rescan")
    asset = client.get("/api/assets/samples").json()[0]

    r = client.post(f"/api/assets/{asset['id']}/analyse")
    assert r.status_code == 200, r.text
    a = r.json()
    assert a["duration"] == 2.0
    assert a["sample_rate"] == 22050
    assert a["channels"] == 1
    assert a["loudness_rms"] > 0.2
    assert a["peak_level"] > 0.4
    assert a["estimated_bpm"] == 120.0
    assert a["bpm_source"] == "filename"
    assert a["estimated_key"] == "A minor"
    assert a["silence_start"] < 0.01
    from app.services.sample_analysis import ANALYSIS_VERSION
    assert a["analysis_version"] == ANALYSIS_VERSION

    after = client.get(f"/api/assets/{asset['id']}").json()
    assert after["analysis_status"] == "analysed"
    assert "120 BPM" in after["generated_description"]


def test_analysis_never_touches_original(client, workspace):
    f = workspace.samples_dir / "kick.wav"
    write_tone(f, seconds=0.3, freq=60)
    before = f.read_bytes()
    client.post("/api/assets/rescan")
    asset = client.get("/api/assets/samples").json()[0]
    client.post(f"/api/assets/{asset['id']}/analyse")
    assert f.read_bytes() == before


def test_search(client, workspace):
    write_tone(workspace.samples_dir / "bass loop - 140 BPM.wav", seconds=2.0, freq=80)
    write_tone(workspace.samples_dir / "slow pad - 80 BPM.wav", seconds=2.0)
    client.post("/api/assets/rescan")
    for a in client.get("/api/assets/samples").json():
        client.post(f"/api/assets/{a['id']}/analyse")

    hits = client.get("/api/assets/search?bpm_min=120&bpm_max=160").json()
    assert len(hits) == 1
    assert "140" in hits[0]["filename"]

    hits = client.get("/api/assets/search?text=pad").json()
    assert len(hits) == 1
    assert "pad" in hits[0]["filename"]

    # tag search after user tagging
    asset = client.get("/api/assets/samples").json()[0]
    client.patch(f"/api/assets/{asset['id']}/metadata", json={"tags": ["dark"]})
    hits = client.get("/api/assets/search?tags=dark").json()
    assert len(hits) == 1


def test_a_name_tells_kind_tempo_and_key():
    from app.services.sample_names import bpm_of, key_of, kind_of, title_of
    for name, kind, bpm, key, title in [
            ("Vista Chill Guitar Loop 9 - 140 BPM D Maj.wav", "guitar", 140, "D major", "Vista Chill Guitar Loop 9"),
            ("Vista Melody Loop 4 - 88 BPM A Min Keys.wav", "keys", 88, "A minor", "Vista Melody Loop 4 - Keys"),
            ("Vista Future Bass Drop Loop 4 - 150 BPM D# Maj Chords.wav", "melody", 150, "D# major", None),
            ("Vista Percussion Loop 13 - 160 BPM.wav", "drums", 160, None, "Vista Percussion Loop 13"),
            ("808 1 - C.wav", "bass", None, "C", "808 1"),
            ("ClosedHihat_3.wav", "hihat", None, None, "ClosedHihat 3"),
            ("Type A Beat.wav", "drums", None, None, "Type A Beat"),
            ("That was it.wav", "other", None, None, "That was it"),
            ("Winter Sun - 78 BPM G# Min.wav", "melody", 78, "G# minor", "Winter Sun")]:
        assert (kind_of(name), bpm_of(name), key_of(name)) == (kind, bpm, key), name
        assert title is None or title_of(name) == title


def test_browse_lists_samples_in_short_lines(client, workspace):
    write_tone(workspace.samples_dir / "Night Guitar Loop - 120 BPM E Min.wav", seconds=2.0)
    write_tone(workspace.samples_dir / "Night Kick 2 - F.wav", seconds=0.2)
    assert client.post("/api/assets/rescan").json()["to_analyse"] == 0   # done at once in tests
    loop, kick = client.get("/api/assets/samples/browse").json()
    assert loop["kind"] == "guitar" and loop["loop"] and loop["seconds"] == 2.0
    assert (loop["bpm"], loop["key"], loop["title"]) == (120, "E minor", "Night Guitar Loop")
    assert kick["kind"] == "kick" and not kick["loop"] and kick["bpm"] is None


def test_a_measured_tempo_counts_only_when_it_gives_whole_bars():
    from app.services.sample_analysis import trusted_bpm
    assert trusted_bpm("x.wav", {"estimated_bpm": 120, "duration": 4.0}) == 120
    assert trusted_bpm("x.wav", {"estimated_bpm": 120, "duration": 4.7}) is None
    assert trusted_bpm("x - 90 BPM.wav", {}) == 90


def test_a_loop_follows_the_tempo_of_the_song(client, workspace):
    import pytest

    from app.models.song import Clip, SongProject, Track
    from app.services.capabilities import ffmpeg_path
    from app.services.render.sample_renderer import SAMPLE_RATE, follow_tempo, render_sample_track
    from app.services.render.soundfont_renderer import track_fingerprint
    if not ffmpeg_path():
        pytest.skip("needs ffmpeg")
    write_tone(workspace.samples_dir / "Night Synth Loop - 128 BPM.wav", seconds=8 * 60 / 128, freq=440)
    client.post("/api/assets/rescan")
    sample = client.get("/api/assets/samples/browse").json()[0]
    t = np.arange(int(8 * 60 / 128 * SAMPLE_RATE)) / SAMPLE_RATE
    tone = np.repeat(np.sin(2 * np.pi * 440 * t)[:, None], 2, axis=1).astype(np.float32)
    for bpm in (120, 128, 64, 140):
        out = follow_tempo(tone, 128, bpm)
        beats = 4 if bpm == 64 else 8           # 64 is 128 in half time
        assert len(out) == round(beats * 60 / bpm * SAMPLE_RATE) or bpm == 64 and len(out) == len(tone)
        middle = out[SAMPLE_RATE:SAMPLE_RATE * 2, 0]
        assert abs(np.argmax(np.abs(np.fft.rfft(middle))) - 440) <= 2      # same pitch
    clip = Clip(clip_type="sample", start_beat=0, duration_beats=16, loop=True,
                source_asset_id=sample["id"])
    track = Track(name="Loop", track_type="sample", clips=[clip])
    song = SongProject(title="x", bpm=120, tracks=[track])
    plain = track_fingerprint(song, track)
    assert "source_bpm" not in track.model_dump_json()      # older stems stay valid
    clip.source_bpm = sample["bpm"]
    assert track_fingerprint(song, track) != plain
    render_sample_track(song, track, workspace.root / "out.wav")
    data, rate = sf.read(str(workspace.root / "out.wav"))
    assert np.abs(data[int(7.9 * rate):int(7.95 * rate)]).max() > 0.2
    assert Clip.model_validate(clip.model_dump()).source_bpm == 128
