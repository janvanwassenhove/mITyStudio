"""Phase 3: SongProject create/load/save/validate."""
from __future__ import annotations

from app.models.song import Track


def make_project(client, **overrides) -> dict:
    body = {"title": "Test Song", "bpm": 120, "key": "C major",
            "time_signature": "4/4", **overrides}
    r = client.post("/api/projects", json=body)
    assert r.status_code == 201, r.text
    return r.json()


def test_create_and_load_project(client):
    p = make_project(client, title="My Song", style="punk")
    assert p["title"] == "My Song"
    got = client.get(f"/api/projects/{p['id']}").json()
    assert got["id"] == p["id"]
    assert got["style"] == "punk"

    listed = client.get("/api/projects").json()
    assert len(listed) == 1
    assert listed[0]["title"] == "My Song"


def test_update_project_with_structure(client):
    p = make_project(client)
    p["sections"] = [
        {"name": "Verse", "start_bar": 0, "length_bars": 8},
        {"name": "Chorus", "start_bar": 8, "length_bars": 8},
    ]
    p["tracks"] = [{
        "name": "Bass", "track_type": "bass",
        "clips": [{
            "clip_type": "midi", "start_beat": 0, "duration_beats": 16,
            "note_events": [
                {"midi_note": 40, "start_beat": 0, "duration_beats": 1},
                {"midi_note": 43, "start_beat": 4, "duration_beats": 1},
            ],
        }],
    }]
    r = client.put(f"/api/projects/{p['id']}", json=p)
    assert r.status_code == 200, r.text
    got = r.json()
    assert len(got["sections"]) == 2
    assert got["tracks"][0]["clips"][0]["note_events"][0]["pitch"] == "E2"

    v = client.post(f"/api/projects/{p['id']}/validate").json()
    assert v["valid"] is True


def test_invalid_project_rejected(client):
    p = make_project(client)
    # overlapping sections
    p["sections"] = [
        {"name": "A", "start_bar": 0, "length_bars": 8},
        {"name": "B", "start_bar": 4, "length_bars": 8},
    ]
    r = client.put(f"/api/projects/{p['id']}", json=p)
    assert r.status_code == 422
    assert "overlap" in str(r.json()["detail"])

    # bad midi note
    p2 = make_project(client)
    p2["tracks"] = [{"name": "X", "track_type": "keys", "clips": [{
        "clip_type": "midi", "start_beat": 0, "duration_beats": 4,
        "note_events": [{"midi_note": 200, "start_beat": 0, "duration_beats": 1}]}]}]
    assert client.put(f"/api/projects/{p2['id']}", json=p2).status_code == 422

    # bad time signature
    assert client.post("/api/projects", json={
        "title": "x", "time_signature": "waltz"}).status_code == 422


def test_track_referencing_unknown_asset_rejected(client):
    p = make_project(client)
    p["tracks"] = [{"name": "Piano", "track_type": "keys",
                    "instrument_config": {"soundfont_asset_id": "nope"}}]
    r = client.put(f"/api/projects/{p['id']}", json=p)
    assert r.status_code == 422
    assert "not found" in str(r.json()["detail"])


def _with_lost_soundfont(client):
    """A song whose SoundFont was deleted after it was chosen."""
    from app.services import project_repo
    p = make_project(client)
    song = project_repo.load_project(p["id"])
    song.tracks.append(Track(name="Piano", track_type="keys"))
    song.tracks[0].instrument_config.soundfont_asset_id = "gone"
    project_repo.save_project(song)
    return client.get(f"/api/projects/{p['id']}").json()


def test_a_lost_soundfont_does_not_make_the_song_read_only(client):
    p = _with_lost_soundfont(client)
    p["tracks"][0]["volume"] = 0.5
    assert client.put(f"/api/projects/{p['id']}", json=p).status_code == 200
    # a second, newly chosen unknown font is still refused
    p["tracks"][0]["instrument_config"]["soundfont_asset_id"] = "nope"
    assert client.put(f"/api/projects/{p['id']}", json=p).status_code == 422


def test_chat_can_edit_a_song_with_a_lost_soundfont(client):
    p = _with_lost_soundfont(client)
    r = client.post(f"/api/projects/{p['id']}/chat",
                    json={"message": "set tempo to 135 bpm"}).json()
    assert r["project"]["bpm"] == 135
    assert all(o["applied"] for o in r["operations"])


def test_a_refused_edit_is_not_reported_as_done(client):
    from app.models.operations import ChatOperation
    from app.services import operation_session, project_repo
    p = _with_lost_soundfont(client)
    song = project_repo.load_project(p["id"])
    import app.services.operation_applier as applier
    real = applier.apply_operations

    def breaks_a_reference(project, ops):
        results = real(project, ops)
        project.tracks[0].instrument_config.soundfont_asset_id = "nope"
        return results

    applier.apply_operations = breaks_a_reference
    try:
        saved, results = operation_session.apply_and_save(
            song, [ChatOperation(op_type="change_tempo",
                                 params={"bpm": 90})], [])
    finally:
        applier.apply_operations = real
    assert saved.bpm != 90
    assert results and not any(r.applied for r in results)


def test_unknown_project_404(client):
    assert client.get("/api/projects/missing").status_code == 404
    assert client.put("/api/projects/missing", json={"title": "x"}).status_code == 404


def test_reading_while_saving_never_fails(workspace):
    """Windows refuses a read for a moment while a file is being replaced."""
    import threading
    import time

    from app.models.song import SongProject
    from app.services import project_repo
    p = project_repo.save_project(SongProject(title="busy"))
    end, errors = time.monotonic() + 3, []

    def run(action):
        while time.monotonic() < end:
            try:
                action()
            except Exception as e:  # noqa: BLE001 - reported below
                errors.append(repr(e))
                return

    threads = [threading.Thread(target=run, args=(a,)) for a in (
        lambda: project_repo.save_project(p.model_copy(deep=True)),
        *[lambda: project_repo.load_project(p.id)] * 3,
        project_repo.list_projects)]
    for t in threads:
        t.start()
    for t in threads:
        t.join()
    assert not errors
