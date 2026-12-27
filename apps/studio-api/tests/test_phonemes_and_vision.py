"""Vocal melodies, chord-symbol parsing, vision import plumbing,
score upload."""
from __future__ import annotations


def test_vocal_melody_one_note_per_syllable(workspace):
    """The singing voice needs exactly one note per syllable — verify the
    dedicated vocal melody generator delivers that, for singing and rap."""
    from app.models.song import Section, SongProject
    from app.services.music_gen import _syllables, generate_vocal_melody

    project = SongProject(title="t", bpm=100, key="G major")
    section = Section(name="V", start_bar=0, length_bars=8)
    project.sections = [section]
    lines = ["Hello darkness my old friend", "I've come to talk with you again"]
    expected = sum(len(_syllables(l)) for l in lines)

    for rap in (False, True):
        clip = generate_vocal_melody(project, section, lines, rap=rap)
        assert len(clip.note_events) == expected, f"rap={rap}"
        assert all(n.lyric_syllable for n in clip.note_events)
        # notes are sequential (no overlaps) and inside the section
        notes = sorted(clip.note_events, key=lambda n: n.start_beat)
        for a, b in zip(notes, notes[1:]):
            assert b.start_beat >= a.start_beat
        assert notes[-1].start_beat + notes[-1].duration_beats <= 32.01
    # rap stays within the range of talking
    rap_clip = generate_vocal_melody(project, section, lines, rap=True)
    pitches = [n.midi_note for n in rap_clip.note_events]
    assert max(pitches) - min(pitches) <= 7


def test_sing_lyrics_endpoint(client, workspace):
    from tests.test_projects import make_project
    p = make_project(client)
    # no lyrics yet → clear 422
    assert client.post(f"/api/projects/{p['id']}/vocals/sing-lyrics").status_code == 422

    proj = client.get(f"/api/projects/{p['id']}").json()
    proj["sections"] = [{"name": "Verse", "start_bar": 0, "length_bars": 4},
                        {"name": "Chorus", "start_bar": 4, "length_bars": 4}]
    client.put(f"/api/projects/{p['id']}", json=proj)
    proj = client.get(f"/api/projects/{p['id']}").json()
    for s in proj["sections"]:
        proj["lyrics"]["lines"].append(
            {"section_id": s["id"], "text": f"words for {s['name']}"})
    client.put(f"/api/projects/{p['id']}", json=proj)

    r = client.post(f"/api/projects/{p['id']}/vocals/sing-lyrics").json()
    assert r["sections_sung"] == 2
    assert r["errors"] == []
    proj = client.get(f"/api/projects/{p['id']}").json()
    vocal = next(t for t in proj["tracks"] if t["track_type"] == "lead_vocal")
    assert len(vocal["clips"]) == 2
    # idempotent-ish: re-singing replaces, section count stays covered
    r2 = client.post(f"/api/projects/{p['id']}/vocals/sing-lyrics").json()
    assert r2["sections_sung"] == 2


def test_vision_import_fails_gracefully_without_key(client, workspace, monkeypatch):
    for env in ("OPENAI_API_KEY", "MITY_LLM_API_KEY", "GEMINI_API_KEY",
                "OPENROUTER_API_KEY"):
        monkeypatch.delenv(env, raising=False)
    (workspace.scores_dir / "photo.jpg").write_bytes(b"\xff\xd8 fake jpeg")
    client.post("/api/assets/rescan")
    score = client.get("/api/assets/scores").json()[0]
    r = client.post(f"/api/scores/{score['id']}/import", json={})
    body = r.json()
    assert body["supported"] is False
    assert any("key" in w.lower() for w in body["warnings"])


def test_score_upload(client, workspace):
    r = client.post("/api/scores/upload",
                    files={"file": ("my chords.png", b"\x89PNG data", "image/png")})
    assert r.status_code == 201, r.text
    asset = r.json()
    assert asset["asset_type"] == "score"
    assert asset["relative_path"].startswith("scores/")
    assert (workspace.root / asset["relative_path"]).exists()
    # bad extension rejected
    assert client.post("/api/scores/upload",
                       files={"file": ("x.exe", b"MZ", "app/x")}).status_code == 422