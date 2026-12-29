from __future__ import annotations

import math
import re
import time
import uuid
from datetime import datetime, timezone
from pathlib import Path

from fastapi import APIRouter, File, HTTPException, UploadFile
from pydantic import BaseModel

from ..config import get_config
from ..models.asset import SCORE_EXTENSIONS, Asset
from ..services import asset_repo, project_repo, score_import
from ..services.score_import import ScoreImportResult

router = APIRouter(prefix="/api/scores", tags=["scores"])


@router.post("/upload", status_code=201)
async def upload_score(file: UploadFile = File(...)) -> Asset:
    """Upload a score/chord sheet/tab (MIDI, MusicXML, GP, PDF, or a photo
    as JPG/PNG) into scores/ and register it as a score asset."""
    cfg = get_config()
    name = file.filename or "score"
    ext = Path(name).suffix.lower()
    if ext not in SCORE_EXTENSIONS:
        raise HTTPException(422, f"unsupported score format {ext!r} "
                                 f"(supported: {', '.join(sorted(SCORE_EXTENSIONS))})")
    stem = re.sub(r"[^\w\- ]+", "_", Path(name).stem)[:80] or "score"
    stamp = datetime.now(timezone.utc).strftime("%Y%m%d-%H%M%S")
    content = await file.read()
    if not content:
        raise HTTPException(422, "uploaded file is empty")
    # two with the same name in one second: both are kept
    n = 1
    while True:
        more = f"-{n}" if n > 1 else ""
        dest = cfg.scores_dir / f"{stem}_{stamp}{more}{ext}"
        try:
            with dest.open("xb") as f:
                f.write(content)
            break
        except FileExistsError:
            n += 1
    asset = Asset(
        id=uuid.uuid4().hex, asset_type="score", filename=dest.name,
        original_path=str(dest),
        relative_path=dest.relative_to(cfg.root).as_posix(),
        extension=ext, file_size=len(content),
        modified_at=datetime.now(timezone.utc).isoformat(),
        created_at=datetime.now(timezone.utc).isoformat(), source="upload")
    asset_repo.upsert_asset(asset)
    return asset


class ImportToProjectRequest(BaseModel):
    create_project: bool = False
    title: str | None = None
    style: str = ""
    fresh: bool = False      # read a photo or PDF again


# how far the reading of a photo or PDF is, by asset
_progress: dict[str, dict] = {}
_USUAL_SECONDS = 50.0      # of one step: the AI says nothing until it is done


def _span(stage: str, page: int, pages: int) -> tuple[float, float]:
    """Which part of the bar a step takes. The first page is read by itself,
    the others together."""
    if stage == "building":
        return 0.96, 0.99
    first = 0.95 if pages <= 1 else 0.55
    low, high = (0.02, first) if page <= 1 else (first, 0.95)
    middle = low + 0.6 * (high - low)
    return (middle, high) if stage == "checking" else (low, middle)


def _value(p: dict) -> float:
    """Slower and slower towards the end of a step, never past it."""
    gone = time.monotonic() - p["since"]
    return p["low"] + (p["high"] - p["low"]) * (
        1 - math.exp(-gone / _USUAL_SECONDS))


@router.get("/{asset_id}/progress")
def import_progress(asset_id: str) -> dict:
    p = _progress.get(asset_id)
    if p is None:
        return {"stage": ""}
    return {"stage": p["stage"], "page": p["page"], "pages": p["pages"],
            "value": round(_value(p), 3)}


@router.post("/{asset_id}/import")
def import_score(asset_id: str, req: ImportToProjectRequest | None = None) -> dict:
    asset = asset_repo.get_asset(asset_id)
    if asset is None:
        raise HTTPException(404, "asset not found")
    if asset.asset_type != "score":
        raise HTTPException(400, f"asset is {asset.asset_type}, not a score")
    if asset.is_missing:
        raise HTTPException(410, "score file is missing on disk")

    def tell(stage: str, page: int = 0, pages: int = 0) -> None:
        old = _progress.get(asset_id)
        if old:
            page, pages = page or old["page"], pages or old["pages"]
        low, high = _span(stage, page, pages)
        if old:                            # a bar never goes back
            low = max(low, _value(old))
        _progress[asset_id] = {"stage": stage, "page": page, "pages": pages,
                               "low": low, "high": max(low, high),
                               "since": time.monotonic()}
    try:
        result: ScoreImportResult = score_import.import_score(
            asset, tell, fresh=bool(req and req.fresh))
    finally:
        _progress.pop(asset_id, None)
    payload = result.model_dump()

    if req and req.create_project:
        if not result.supported or not result.detected_tracks:
            raise HTTPException(422, {"message": "score could not be imported",
                                      "warnings": result.warnings})
        title = req.title or asset.filename.rsplit(".", 1)[0]
        project = score_import.project_from_import(result, title, req.style)
        project_repo.save_project(project)
        payload["project_id"] = project.id
    return payload
