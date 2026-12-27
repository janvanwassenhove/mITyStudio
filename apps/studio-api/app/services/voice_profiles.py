"""Voice profile management. Consent is mandatory: a profile cannot be
created without consent_confirmed=True, and recordings never become profiles
automatically."""
from __future__ import annotations

import re
from pathlib import Path

from ..config import get_config
from ..db import get_db
from ..models.voice import CreateVoiceProfileRequest, VoiceProfile
from . import asset_repo


class ConsentRequired(Exception):
    pass


class InvalidSourceRecording(Exception):
    pass


def create_profile(req: CreateVoiceProfileRequest) -> VoiceProfile:
    if not req.consent_confirmed:
        raise ConsentRequired(
            "creating a voice profile requires explicit consent "
            "(consent_confirmed must be true)")
    for rid in req.source_recording_ids:
        asset = asset_repo.get_asset(rid)
        if asset is None or asset.asset_type != "voice_recording":
            raise InvalidSourceRecording(
                f"{rid} is not a registered voice recording")
    if req.consent_recording_id:
        c = asset_repo.get_asset(req.consent_recording_id)
        if c is None or c.asset_type != "voice_recording":
            raise InvalidSourceRecording(
                "consent_recording_id is not a registered voice recording")
    profile = VoiceProfile(**req.model_dump())
    from ..models.song import now_iso
    profile.consent_recorded_at = now_iso()  # persistent audit timestamp
    get_db().execute(
        "INSERT INTO voice_profiles (id, data) VALUES (?, ?)",
        (profile.id, profile.model_dump_json()))
    get_db().commit()

    # register as an asset so it shows up in the Asset Library
    from ..models.asset import Asset
    asset_repo.upsert_asset(Asset(
        id=profile.id, asset_type="voice_profile", filename=profile.name,
        original_path="", relative_path=f"voices/profiles/{profile.id}",
        extension="", source="upload",
        user_description=f"voice profile ({profile.performer_alias or 'unnamed performer'})",
        license_notes=profile.usage_restrictions))
    return profile


def _read(data: str) -> VoiceProfile:
    """Voices once got the name of their file ("ann_20260101-120000 voice");
    show the person instead."""
    p = VoiceProfile.model_validate_json(data)
    p.name = re.sub(r"_\d{8}-\d{6}( voice)?$", "", p.name) or p.name
    return p


def get_profile(profile_id: str) -> VoiceProfile | None:
    row = get_db().execute("SELECT data FROM voice_profiles WHERE id=?",
                           (profile_id,)).fetchone()
    return _read(row["data"]) if row else None


def list_profiles() -> list[VoiceProfile]:
    rows = get_db().execute("SELECT data FROM voice_profiles").fetchall()
    return [_read(r["data"]) for r in rows]


def update_profile(profile: VoiceProfile) -> None:
    get_db().execute("UPDATE voice_profiles SET data=? WHERE id=?",
                     (profile.model_dump_json(), profile.id))
    get_db().execute("UPDATE assets SET filename=? WHERE id=? "
                     "AND asset_type='voice_profile'", (profile.name, profile.id))
    get_db().commit()


def delete_profile(profile_id: str) -> bool:
    """Remove a voice profile (and its asset-library mirror). Source
    recordings are never touched. Tracks referencing it fall back to the
    default voice at render time."""
    # biometric data must not outlive the profile it belongs to
    from . import face_id
    face_id.delete_template(profile_id)
    cur = get_db().execute("DELETE FROM voice_profiles WHERE id=?",
                           (profile_id,))
    get_db().execute("DELETE FROM assets WHERE id=? AND asset_type='voice_profile'",
                     (profile_id,))
    get_db().commit()
    return cur.rowcount > 0


def used_by(recording_id: str) -> list[str]:
    """Names of the voices that need this recording."""
    return [p.name for p in list_profiles()
            if recording_id in p.source_recording_ids
            or recording_id == p.consent_recording_id]


def recordings() -> list[dict]:
    voices = list_profiles()
    out = []
    for a in asset_repo.list_assets("voice_recording", include_missing=False):
        length = re.match(r"([\d.]+)s,", a.generated_description)
        out.append({
            "id": a.id, "filename": a.filename, "created_at": a.created_at,
            "seconds": float(length.group(1)) if length else None,
            "used_by": [p.name for p in voices
                        if a.id in p.source_recording_ids
                        or a.id == p.consent_recording_id]})
    return sorted(out, key=lambda r: r["created_at"] or "", reverse=True)


def delete_recording(asset_id: str) -> bool:
    """Erase a recording of someone's voice: the file and what we know of it."""
    asset = asset_repo.get_asset(asset_id)
    if asset is None or asset.asset_type != "voice_recording":
        return False
    folder = get_config().voice_recordings_dir.resolve()
    path = Path(asset.original_path)
    if path.resolve().is_relative_to(folder):
        path.unlink(missing_ok=True)
    get_db().execute("DELETE FROM sample_analyses WHERE asset_id=?", (asset_id,))
    get_db().execute("DELETE FROM assets WHERE id=?", (asset_id,))
    get_db().commit()
    return True
