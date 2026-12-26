"""Phase 2: guided wizard — take QA, range detection, guides, consent audit,
device/tier, confidence."""
from __future__ import annotations

import numpy as np
import soundfile as sf

from tests.test_voice_and_vocals import upload_recording


def _write(path, audio, rate=22050):
    sf.write(str(path), audio.astype(np.float32), rate)


def test_take_qa_verdicts(workspace, tmp_path):
    from app.services.voice_wizard import qa_take
    rate = 22050
    t = np.linspace(0, 3, rate * 3, endpoint=False)

    good = 0.35 * np.sin(2 * np.pi * 220 * t)
    _write(tmp_path / "good.wav", good)
    assert qa_take(tmp_path / "good.wav")["verdict"] == "pass"

    clipped = np.clip(1.6 * np.sin(2 * np.pi * 220 * t), -1, 1)
    _write(tmp_path / "clip.wav", clipped)
    r = qa_take(tmp_path / "clip.wav")
    assert r["verdict"] == "fail"
    assert "clipping detected" in r["issues"]

    quiet = 0.004 * np.sin(2 * np.pi * 220 * t)
    _write(tmp_path / "quiet.wav", quiet)
    r = qa_take(tmp_path / "quiet.wav")
    assert r["verdict"] in ("warn", "fail")
    assert any("quiet" in i or "silence" in i for i in r["issues"])

    short = 0.35 * np.sin(2 * np.pi * 220 * t[: rate // 2])
    _write(tmp_path / "short.wav", short)
    assert "too short" in qa_take(tmp_path / "short.wav")["issues"]


def test_wizard_endpoints(client, workspace):
    # reading the installation status never starts one
    st = client.get("/api/voice/singer/status").json()
    assert st["installed"] is False and st["installing"] is False
    assert isinstance(st["log"], list)

    rec = upload_recording(client)
    qa = client.post(f"/api/voice/recordings/{rec['id']}/qa").json()
    assert qa["verdict"] in ("pass", "warn", "fail")


def test_consent_audit_record(client, workspace):
    rec = upload_recording(client, name="take.wav")
    consent = upload_recording(client, name="consent.wav")
    r = client.post("/api/voice/profiles", json={
        "name": "Wizard Voice", "source_recording_ids": [rec["id"]],
        "consent_confirmed": True,
        "consent_notes": "verbal consent recorded in wizard",
        "consent_recording_id": consent["id"]})
    assert r.status_code == 201, r.text
    p = r.json()
    assert p["consent_recording_id"] == consent["id"]
    assert p["consent_recorded_at"]  # timestamped audit
    # persisted
    got = client.get(f"/api/voice/profiles/{p['id']}").json()
    assert got["consent_recording_id"] == consent["id"]
    # invalid consent clip rejected
    r2 = client.post("/api/voice/profiles", json={
        "name": "X", "source_recording_ids": [rec["id"]],
        "consent_confirmed": True, "consent_recording_id": "invented"})
    assert r2.status_code == 422


def test_confidence_endpoint(client, workspace):
    rec = upload_recording(client)
    p = client.post("/api/voice/profiles", json={
        "name": "V", "source_recording_ids": [rec["id"]],
        "consent_confirmed": True}).json()
    c = client.get(f"/api/voice/profiles/{p['id']}/confidence").json()
    assert 0 <= c["score"] <= 1
    assert c["minutes"] < 1
    assert c["note_codes"] == ["too_short"] and c["score"] < 0.1


def test_twelve_seconds_are_enough():
    from types import SimpleNamespace
    from app.services.voice_wizard import profile_confidence
    who = SimpleNamespace(vocal_range="A2-E4")
    c = profile_confidence(who, [{"minutes": 0.25}])
    assert c["score"] == 1.0 and c["note_codes"] == ["enough_audio"]
    c = profile_confidence(who, [{"minutes": 0.1}, {"minutes": 0.15}])
    assert c["note_codes"] == ["short_takes"]
