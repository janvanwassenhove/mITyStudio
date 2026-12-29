from __future__ import annotations

import re
import uuid
from datetime import datetime, timezone
from pathlib import Path

from fastapi import APIRouter, File, Form, HTTPException, UploadFile

from ..config import get_config
from ..models.asset import AUDIO_EXTENSIONS, Asset
from ..models.voice import CreateVoiceProfileRequest, VoiceProfile
from ..services import asset_repo, voice_profiles
from ..services.voice_profiles import ConsentRequired, InvalidSourceRecording

router = APIRouter(prefix="/api/voice", tags=["voice"])

# browsers record webm/ogg; accept those alongside standard audio formats
_UPLOAD_EXTENSIONS = AUDIO_EXTENSIONS | {".webm"}


@router.post("/recordings/upload", status_code=201)
async def upload_recording(file: UploadFile = File(...),
                           source: str = Form("upload"),
                           user_notes: str = Form(""),
                           tags: str = Form("")) -> Asset:
    cfg = get_config()
    original_name = file.filename or "recording.wav"
    ext = Path(original_name).suffix.lower()
    if ext not in _UPLOAD_EXTENSIONS:
        raise HTTPException(422, f"unsupported audio format {ext!r}")
    if source not in ("upload", "live_recording"):
        raise HTTPException(422, "source must be upload or live_recording")

    stem = re.sub(r"[^\w\- ]+", "_", Path(original_name).stem)[:80] or "recording"
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    dest = cfg.voice_recordings_dir / f"{stem}_{stamp}{ext}"
    dest.parent.mkdir(parents=True, exist_ok=True)
    content = await file.read()
    if not content:
        raise HTTPException(422, "uploaded file is empty")
    dest.write_bytes(content)

    asset = Asset(
        id=uuid.uuid4().hex, asset_type="voice_recording",
        filename=dest.name, original_path=str(dest),
        relative_path=dest.relative_to(cfg.root).as_posix(),
        extension=ext, file_size=len(content),
        modified_at=datetime.now(timezone.utc).isoformat(),
        created_at=datetime.now(timezone.utc).isoformat(),
        source=source, user_description=user_notes,
        tags=[t.strip() for t in tags.split(",") if t.strip()])
    asset_repo.upsert_asset(asset)

    # best-effort duration/channels metadata (never blocks the upload)
    try:
        from ..services.audio_io import read_audio
        data, rate = read_audio(dest)
        asset.generated_description = (
            f"{len(data) / rate:.2f}s, {data.shape[1]}ch @ {rate}Hz, {source}")
        asset_repo.upsert_asset(asset)
    except Exception:
        asset.generated_description = f"{source} (duration unknown)"
        asset_repo.upsert_asset(asset)
    return asset


@router.get("/recordings")
def list_recordings() -> list[dict]:
    """The recordings, how long they are and which voices are made of them."""
    return voice_profiles.recordings()


@router.delete("/recordings/{asset_id}")
def delete_recording(asset_id: str) -> dict:
    """Erase a recording. One that a voice is made of stays."""
    used = voice_profiles.used_by(asset_id)
    if used:
        raise HTTPException(409, f"used by {', '.join(used)}")
    if not voice_profiles.delete_recording(asset_id):
        raise HTTPException(404, "voice recording not found")
    return {"deleted": asset_id}


# --------------------------------------------------------------------------
# the singing voice, and checking a recording
# --------------------------------------------------------------------------

@router.get("/singer/status")
def singer_status(log_lines: int = 40) -> dict:
    """The singing voice: installed or not, whether this computer can run it,
    and how far an installation or a render is."""
    from ..services.singer.install import status
    return status(log_lines)


@router.get("/singer/progress")
def singer_progress() -> dict:
    """What the singing voice is doing right now, for which song or voice, how
    far it is (`share`, 0-1) and how many seconds it still needs (`left`)."""
    from ..services.singer.engine import render_progress
    return render_progress()


@router.post("/singer/install")
def singer_install() -> dict:
    """Download and set up the singing voice in the background; poll
    /voice/singer/status. Calling it again resumes a broken download."""
    from ..services.singer.install import start_install
    return start_install()


@router.post("/singer/stop")
def singer_stop() -> dict:
    """End the singing that is going on. The voice that was there stays."""
    from ..services.singer.engine import stop_singing
    return {"stopped": stop_singing()}


@router.get("/singer/demo/{gender}")
def singer_demo(gender: str) -> FileResponse:
    """Hear a demo voice. These voices belong to nobody."""
    from ..services.singer import DEMO_VOICES
    from ..services.singer.engine import demo_voice
    if gender not in DEMO_VOICES or not demo_voice(gender).exists():
        raise HTTPException(404, "demo voice not available")
    return FileResponse(demo_voice(gender), media_type="audio/wav")


@router.post("/recordings/{asset_id}/qa")
def recording_qa(asset_id: str) -> dict:
    """Per-take quality check: clipping, noise floor, level, silence."""
    from ..services.voice_wizard import qa_take
    asset = asset_repo.get_asset(asset_id)
    if asset is None or asset.asset_type != "voice_recording":
        raise HTTPException(404, "voice recording not found")
    return qa_take(Path(asset.original_path))


@router.get("/profiles/{profile_id}/confidence")
def profile_confidence(profile_id: str) -> dict:
    """What this voice's recordings are good for."""
    from ..services.audio_io import AudioReadError, read_audio
    from ..services.voice_wizard import profile_confidence as conf
    profile = voice_profiles.get_profile(profile_id)
    if profile is None:
        raise HTTPException(404, "voice profile not found")
    recordings = []
    for rid in profile.source_recording_ids:
        a = asset_repo.get_asset(rid)
        if a is None or a.is_missing:
            continue
        entry = {"minutes": 0.0, "wizard_take": "wizard" in (a.tags or [])}
        try:
            data, rate = read_audio(Path(a.original_path))
            entry["minutes"] = len(data) / rate / 60
        except AudioReadError:
            pass
        recordings.append(entry)
    return conf(profile, recordings)


@router.get("/profiles")
def list_profiles() -> list[VoiceProfile]:
    return voice_profiles.list_profiles()


@router.post("/profiles", status_code=201)
def create_profile(req: CreateVoiceProfileRequest) -> VoiceProfile:
    try:
        return voice_profiles.create_profile(req)
    except ConsentRequired as e:
        raise HTTPException(403, str(e))
    except InvalidSourceRecording as e:
        raise HTTPException(422, str(e))


@router.get("/profiles/{profile_id}")
def get_profile(profile_id: str) -> VoiceProfile:
    p = voice_profiles.get_profile(profile_id)
    if p is None:
        raise HTTPException(404, "voice profile not found")
    return p


from fastapi.responses import FileResponse
from pydantic import BaseModel


class VoiceTestRequest(BaseModel):
    language: str = "en"


@router.post("/profiles/{profile_id}/test")
def test_voice(profile_id: str, req: VoiceTestRequest) -> FileResponse:
    """Sing one line in this voice, with the engine that sings the songs."""
    from ..services import singer
    from ..services.singer.engine import SingerError, sing_test_line
    from ..services.singer.reference import build_reference, recordings_of
    profile = voice_profiles.get_profile(profile_id)
    if profile is None:
        raise HTTPException(404, "voice profile not found")
    if not profile.consent_confirmed:
        raise HTTPException(403, "profile has no confirmed consent")
    if not singer.available():
        raise HTTPException(503, "the singing voice is not installed; your "
                            "recordings are kept")
    try:
        out = sing_test_line(build_reference(recordings_of(profile)),
                             req.language, profile.name)
    except (SingerError, RuntimeError) as e:
        raise HTTPException(422, str(e))
    return FileResponse(out, media_type="audio/wav",
                        filename="voice_test.wav")


@router.get("/profiles/{profile_id}/export")
def export_voice(profile_id: str):
    """Portable voice bundle: profile + consent + source recordings
    in one zip — importable on any mITyStudio."""
    from fastapi.responses import FileResponse

    from ..services import bundles
    try:
        path = bundles.export_voice_bundle(profile_id)
    except KeyError:
        raise HTTPException(404, "voice profile not found")
    return FileResponse(path, filename=path.name,
                        media_type="application/zip")


@router.post("/profiles/import")
async def import_voice(file: UploadFile) -> dict:
    from ..services import bundles
    tmp_dir = get_config().analysis_cache_dir / "imports"
    tmp_dir.mkdir(parents=True, exist_ok=True)
    tmp = tmp_dir / (Path(file.filename or "").name or "voice.zip")
    tmp.write_bytes(await file.read())
    try:
        return bundles.import_voice_bundle(tmp)
    except ValueError as e:
        raise HTTPException(422, str(e))
    finally:
        tmp.unlink(missing_ok=True)


@router.delete("/profiles/{profile_id}")
def delete_profile(profile_id: str) -> dict:
    if not voice_profiles.delete_profile(profile_id):
        raise HTTPException(404, "voice profile not found")
    return {"deleted": profile_id}


@router.patch("/profiles/{profile_id}")
def update_profile_notes(profile_id: str, body: dict) -> VoiceProfile:
    p = voice_profiles.get_profile(profile_id)
    if p is None:
        raise HTTPException(404, "voice profile not found")
    if "name" in body:
        name = str(body["name"]).strip()[:80]
        if not name:
            raise HTTPException(422, "a voice needs a name")
        p.name = name
    for field in ("usage_restrictions", "language_notes", "vocal_range",
                  "performer_alias", "status"):
        if field in body:
            setattr(p, field, body[field])
    if "face_consent" in body:
        p.face_consent = bool(body["face_consent"])
        # withdrawing consent must actually erase the biometric template,
        # not just flip a flag
        if not p.face_consent and p.face_enrolled:
            from ..services import face_id
            face_id.delete_template(p.id)
            p.face_enrolled = False
    voice_profiles.update_profile(p)
    return p


# --- face identification ---------------------------------------------------
# A photo is optional decoration; face RECOGNITION is biometric and gated
# behind its own consent flag (agreeing to voice cloning is not agreeing to
# be recognised by camera). Everything runs locally — a face image is never
# sent to the vision LLM. See services/face_id for the full rationale.

_PHOTO_EXTENSIONS = {".jpg", ".jpeg", ".png", ".webp"}


def _photo_path(profile_id: str) -> Path:
    return get_config().voices_dir / "profiles" / f"{profile_id}.photo.jpg"


@router.get("/face/status")
def face_status() -> dict:
    from ..services import face_id
    return face_id.status()


@router.post("/face/install-models")
def face_install_models() -> dict:
    """One-time download of the YuNet detector + SFace recognizer (~37 MB)."""
    from ..services import face_id
    try:
        out = face_id.install_models()
    except face_id.FaceIdError as e:
        raise HTTPException(502, str(e))
    face_id.reset_engines()
    return out


@router.post("/profiles/{profile_id}/photo")
async def set_profile_photo(profile_id: str,
                            file: UploadFile = File(...)) -> VoiceProfile:
    """Attach a photo to a profile (avatar only — no recognition here)."""
    p = voice_profiles.get_profile(profile_id)
    if p is None:
        raise HTTPException(404, "voice profile not found")
    ext = Path(file.filename or "photo.jpg").suffix.lower()
    if ext not in _PHOTO_EXTENSIONS:
        raise HTTPException(415, f"unsupported image type {ext!r}")
    data = await file.read()
    if not data:
        raise HTTPException(422, "empty image")
    dest = _photo_path(profile_id)
    dest.parent.mkdir(parents=True, exist_ok=True)
    dest.write_bytes(data)
    p.photo_path = dest.relative_to(get_config().root).as_posix()
    voice_profiles.update_profile(p)
    return p


@router.get("/profiles/{profile_id}/photo")
def get_profile_photo(profile_id: str) -> FileResponse:
    path = _photo_path(profile_id)
    if not path.exists():
        raise HTTPException(404, "no photo for this profile")
    return FileResponse(path, media_type="image/jpeg")


@router.delete("/profiles/{profile_id}/photo")
def delete_profile_photo(profile_id: str) -> VoiceProfile:
    p = voice_profiles.get_profile(profile_id)
    if p is None:
        raise HTTPException(404, "voice profile not found")
    _photo_path(profile_id).unlink(missing_ok=True)
    p.photo_path = ""
    voice_profiles.update_profile(p)
    return p


@router.post("/profiles/{profile_id}/face-enroll")
async def face_enroll(profile_id: str,
                      file: UploadFile = File(...)) -> dict:
    """Store a face template so this performer can be recognised by camera.
    Requires face_consent on the profile — 403 otherwise, mirroring how
    voice profiles gate on consent_confirmed."""
    from ..services import face_id
    p = voice_profiles.get_profile(profile_id)
    if p is None:
        raise HTTPException(404, "voice profile not found")
    if not p.face_consent:
        raise HTTPException(
            403, "face recognition needs explicit consent for this profile")
    if not face_id.available():
        raise HTTPException(503, "face models are not installed")
    try:
        res = face_id.detect_and_embed(await file.read())
    except face_id.FaceIdError as e:
        raise HTTPException(422, str(e))
    face_id.save_template(profile_id, res.embedding)
    p.face_enrolled = True
    voice_profiles.update_profile(p)
    return {"profile_id": profile_id, "enrolled": True, "box": res.box}


@router.delete("/profiles/{profile_id}/face-enroll")
def face_unenroll(profile_id: str) -> dict:
    """Delete the biometric template (the photo, if any, is kept)."""
    from ..services import face_id
    p = voice_profiles.get_profile(profile_id)
    if p is None:
        raise HTTPException(404, "voice profile not found")
    removed = face_id.delete_template(profile_id)
    p.face_enrolled = False
    voice_profiles.update_profile(p)
    return {"profile_id": profile_id, "removed": removed}


@router.post("/identify")
async def identify_face(file: UploadFile = File(...)) -> dict:
    """Which enrolled performer is this? Only matches profiles that were
    explicitly enrolled; an unconfident match returns profile_id=null so the
    caller asks instead of silently picking the wrong person's voice."""
    from ..services import face_id
    if not face_id.available():
        raise HTTPException(503, "face models are not installed")
    templates = face_id.enrolled_templates()
    if not templates:
        return {"profile_id": None, "confident": False,
                "reason": "no profiles are enrolled for face recognition"}
    try:
        res = face_id.detect_and_embed(await file.read())
    except face_id.FaceIdError as e:
        raise HTTPException(422, str(e))
    out = face_id.match(res.embedding, templates)
    named = voice_profiles.get_profile(out.get("best_profile_id") or "")
    out["name"] = named.name if named else None
    return out
