from __future__ import annotations

from pathlib import Path

from fastapi import APIRouter, File, HTTPException, UploadFile
from fastapi.responses import FileResponse

from ..models.asset import Asset, AssetMetadataPatch
from ..services import asset_repo, asset_scanner

router = APIRouter(prefix="/api/assets", tags=["assets"])


@router.get("")
def list_all(asset_type: str | None = None) -> list[Asset]:
    return asset_repo.list_assets(asset_type)


@router.get("/scores")
def list_scores() -> list[Asset]:
    return asset_repo.list_assets("score")


@router.get("/soundfonts")
def list_soundfonts() -> list[Asset]:
    return asset_repo.list_assets("soundfont")


@router.get("/samples")
def list_samples() -> list[Asset]:
    return asset_repo.list_assets("sample")


@router.get("/voice-recordings")
def list_voice_recordings() -> list[Asset]:
    return asset_repo.list_assets("voice_recording")


@router.post("/rescan")
def rescan() -> dict:
    result = asset_scanner.rescan()
    # new soundfonts get category tags from their preset inventory so both
    # the user and the AI planner can search them meaningfully
    from ..services import sample_analysis
    from ..services.sf2_parser import tag_soundfonts
    result["soundfonts_tagged"] = tag_soundfonts()
    result["to_analyse"] = sample_analysis.analyse_pending()
    return result


@router.post("/upload", status_code=201)
def upload(file: UploadFile = File(...)) -> Asset:
    """Add a sample or a SoundFont from anywhere on the computer."""
    from ..services import sample_analysis
    from ..services.sf2_parser import tag_soundfonts
    try:
        asset = asset_scanner.add_file(file.filename or "", file.file)
    except asset_scanner.UnsupportedFile as e:
        raise HTTPException(422, f"unsupported file: {e}")
    if asset.asset_type == "soundfont":
        tag_soundfonts()
    else:
        sample_analysis.analyse_pending()
    return asset_repo.get_asset(asset.id) or asset


@router.get("/samples/browse")
def browse_samples() -> list[dict]:
    """All samples in short lines: kind, tempo, key, length."""
    from ..services import sample_analysis
    return sample_analysis.browse()


@router.get("/search")
def search(text: str | None = None, tags: str | None = None,
           bpm_min: float | None = None, bpm_max: float | None = None,
           key: str | None = None, asset_type: str | None = None) -> list[dict]:
    from ..services import sample_analysis
    tag_list = [t.strip() for t in tags.split(",") if t.strip()] if tags else None
    return sample_analysis.search_assets(
        text=text, tags=tag_list, bpm_min=bpm_min, bpm_max=bpm_max,
        key=key, asset_type=asset_type)


@router.get("/instruments")
def instruments() -> list[dict]:
    """Categorized instrument catalog: the built-in synth patches (always
    available) merged with every SoundFont preset, grouped for browsing."""
    from ..services.asset_retrieval import _merged_catalog
    return _merged_catalog()


@router.get("/synth-patches")
def synth_patches() -> list[dict]:
    """DSP parameters of every built-in synth patch — the single source of
    truth the browser's real-time WebAudio synth reads so both engines match."""
    from ..services.render.synth_engine import synth_patch_specs
    return synth_patch_specs()


@router.get("/soundfont-presets/search")
def search_presets(q: str, limit: int = 40) -> list[dict]:
    """Search preset names across ALL SoundFonts — 'conga', 'trombone',
    'rhodes', 'overdrive'… Returns (asset, bank, program) ready to assign."""
    from ..services.sf2_parser import _categorize_preset, get_preset_inventory
    ql = q.strip().lower()
    if not ql:
        return []
    hits: list[dict] = []
    for asset in asset_repo.list_assets("soundfont", include_missing=False):
        if asset.extension not in (".sf2", ".sf3"):
            continue
        inv = get_preset_inventory(asset.id, Path(asset.original_path)) or {}
        for p in inv.get("presets", []):
            if ql in p["name"].lower():
                hits.append({"asset_id": asset.id, "soundfont": asset.filename,
                             "preset": p["name"], "bank": p["bank"],
                             "program": p["program"],
                             "category": _categorize_preset(
                                 p["name"], p["bank"], p["program"],
                                 asset.filename)})
                if len(hits) >= limit:
                    return hits
    return hits


@router.get("/{asset_id}")
def get_one(asset_id: str) -> Asset:
    asset = asset_repo.get_asset(asset_id)
    if asset is None:
        raise HTTPException(404, "asset not found")
    return asset


@router.patch("/{asset_id}/metadata")
def patch_metadata(asset_id: str, patch: AssetMetadataPatch) -> Asset:
    asset = asset_repo.update_metadata(
        asset_id, tags=patch.tags, user_description=patch.user_description,
        license_notes=patch.license_notes)
    if asset is None:
        raise HTTPException(404, "asset not found")
    return asset


_MEDIA_TYPES = {".wav": "audio/wav", ".mp3": "audio/mpeg", ".flac": "audio/flac",
                ".ogg": "audio/ogg", ".aiff": "audio/aiff", ".aif": "audio/aiff",
                ".m4a": "audio/mp4", ".mid": "audio/midi", ".midi": "audio/midi",
                ".pdf": "application/pdf"}


@router.get("/{asset_id}/file")
def serve_file(asset_id: str) -> FileResponse:
    """Serve the asset file for preview/download (read-only)."""
    asset = asset_repo.get_asset(asset_id)
    if asset is None:
        raise HTTPException(404, "asset not found")
    path = Path(asset.original_path)
    if not path.exists():
        raise HTTPException(410, "file is missing on disk")
    media = _MEDIA_TYPES.get(asset.extension, "application/octet-stream")
    return FileResponse(path, media_type=media, filename=asset.filename)


@router.get("/{asset_id}/soundfont-presets")
def soundfont_presets(asset_id: str) -> dict:
    """Preset inventory of a SoundFont asset + file metadata (INFO chunk:
    author/copyright/…) + per-category counts for the library detail pane."""
    asset = asset_repo.get_asset(asset_id)
    if asset is None:
        raise HTTPException(404, "asset not found")
    if asset.asset_type != "soundfont":
        raise HTTPException(400, "not a soundfont")
    from ..services.sf2_parser import _categorize_preset, get_preset_inventory
    inv = dict(get_preset_inventory(asset.id, Path(asset.original_path)) or {})
    cats: dict[str, int] = {}
    # tag every preset with its category so the pickers can show a matching
    # instrument icon — the classifier lives here, never duplicated in TS
    presets = []
    for p in inv.get("presets", []):
        c = _categorize_preset(p.get("name", ""), p["bank"], p["program"],
                               asset.filename)
        cats[c] = cats.get(c, 0) + 1
        presets.append({**p, "category": c})
    inv["presets"] = presets
    inv["categories"] = sorted(
        ({"category": c, "count": n} for c, n in cats.items()),
        key=lambda x: -x["count"])
    return inv


@router.post("/{asset_id}/analyse")
def analyse(asset_id: str) -> dict:
    from ..services import sample_analysis
    asset = asset_repo.get_asset(asset_id)
    if asset is None:
        raise HTTPException(404, "asset not found")
    if asset.asset_type not in ("sample", "voice_recording"):
        raise HTTPException(400, f"cannot analyse asset of type {asset.asset_type}")
    return sample_analysis.analyse_asset(asset)
