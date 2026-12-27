"""Vocal melodies, chord-symbol parsing, vision import plumbing,
score upload."""
from __future__ import annotations


def test_chord_symbol_parser(workspace):
    from app.services.score_vision import chord_to_midis

    assert chord_to_midis("C") == [48, 52, 55]
    assert chord_to_midis("Em") == [52, 55, 59]
    assert chord_to_midis("G7") == [55, 59, 62, 65]
    assert chord_to_midis("F#m7") == [54, 57, 61, 64]
    assert chord_to_midis("Bb") == [58, 62, 65]
    assert chord_to_midis("Dsus4") == [50, 55, 57]
    assert chord_to_midis("Adim") == [57, 60, 63]
    assert chord_to_midis("??") is None


def test_vision_import_builds_project(client, workspace, monkeypatch):
    """Vision path with a mocked LLM response — no network needed."""
    (workspace.scores_dir / "sheet.png").write_bytes(b"\x89PNG fake")
    client.post("/api/assets/rescan")
    score = next(s for s in client.get("/api/assets/scores").json()
                 if s["extension"] == ".png")

    from app.services import score_vision
    monkeypatch.setattr(score_vision, "_load_image_bytes",
                        lambda p: (b"img", "image/png"))
    monkeypatch.setattr(score_vision, "extract_song_data", lambda i, m: {
        "title": "Linoleum", "bpm": 168, "key": "E minor",
        "time_signature": "4/4",
        "sections": [
            {"name": "Verse", "chords": ["Em", "C", "G", "D"],
             "lyrics": ["Possessions never meant anything to me"]},
            {"name": "Chorus", "chords": ["C", "D", "Em", "Em"],
             "lyrics": ["And that's okay"]},
        ]})

    r = client.post(f"/api/scores/{score['id']}/import",
                    json={"create_project": True, "title": "From Sheet"})
    assert r.status_code == 200, r.text
    pid = r.json()["project_id"]
    proj = client.get(f"/api/projects/{pid}").json()
    assert proj["bpm"] == 168
    assert proj["key"] == "E minor"
    assert [s["name"] for s in proj["sections"]] == ["Verse", "Chorus"]
    assert proj["sections"][1]["start_bar"] == 4
    # lyrics present → a singing lead vocal is created automatically
    assert {t["track_type"] for t in proj["tracks"]} == \
        {"guitar", "bass", "lead_vocal"}
    total_notes = sum(len(c["note_events"]) for t in proj["tracks"]
                      for c in t["clips"])
    assert total_notes > 40
    assert any("Possessions" in l["text"] for l in proj["lyrics"]["lines"])
    vocal = next(t for t in proj["tracks"] if t["track_type"] == "lead_vocal")
    assert len(vocal["clips"]) == 2  # one melody per lyric section
    assert any(n["lyric_syllable"] for c in vocal["clips"]
               for n in c["note_events"])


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