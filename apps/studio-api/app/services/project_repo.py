"""SongProject persistence: one folder per project under projects/,
containing project.json. Local-first and human-readable."""
from __future__ import annotations

import json
import logging
import os
import threading
import time
import uuid

from pydantic import ValidationError

from ..config import get_config
from ..models.song import SongProject
from . import asset_repo

log = logging.getLogger(__name__)


class ProjectNotFound(Exception):
    pass


class ProjectValidationFailed(Exception):
    def __init__(self, errors: list[str]) -> None:
        self.errors = errors
        super().__init__("; ".join(errors))


def _project_path(project_id: str):
    return get_config().projects_dir / project_id / "project.json"


def save_project(project: SongProject) -> SongProject:
    project.touch()
    path = _project_path(project.id)
    path.parent.mkdir(parents=True, exist_ok=True)
    _write_atomic(path, project.model_dump_json(indent=2))
    return project


def save_stems(rendered: SongProject) -> SongProject:
    """Store the result of a render without touching anything else. Singing
    takes minutes; what the user changed meanwhile must survive, so the stems
    go into the project as it is NOW. A track that changed keeps the new stem:
    its fingerprint no longer matches, so it is rendered again."""
    try:
        current = load_project(rendered.id)
    except ProjectNotFound:       # deleted while rendering
        return rendered
    tracks = {t.id for t in current.tracks}
    current.stems = [s for s in rendered.stems if s.track_id in tracks]
    current.midi_files = rendered.midi_files
    current.render_status = rendered.render_status
    return save_project(current)


# On Windows a file cannot be replaced while it is being read, nor read while
# it is being replaced. Within this process they take turns; the retries are
# for the MCP server, which is another process.
_turn = threading.Lock()


def _write_atomic(path, text: str) -> None:
    """Replace the file in one step: the MCP server is a second process, so
    the app must never read a half-written project."""
    tmp = path.with_name(f"{path.name}.{uuid.uuid4().hex}.tmp")
    tmp.write_text(text, encoding="utf-8")
    for attempt in range(20):
        try:
            with _turn:
                os.replace(tmp, path)
            return
        except PermissionError:      # Windows: a reader has the file open
            if attempt == 19:
                tmp.unlink(missing_ok=True)
                raise
            time.sleep(0.05)


def _read(path) -> str:
    """The other side of _write_atomic."""
    for attempt in range(20):
        try:
            with _turn:
                return path.read_text(encoding="utf-8")
        except PermissionError:
            if attempt == 19:
                raise
            time.sleep(0.02)
    raise AssertionError("unreachable")


# --- changes made from outside the app (MCP) ------------------------------
# The studio UI keeps the project in memory and saves it whole. It polls this
# revision to pick up outside changes, and sends it along when saving so an
# outdated copy can never overwrite them.

def _external_path(project_id: str):
    return _project_path(project_id).with_name("external-revision.txt")


def external_revision(project_id: str) -> str:
    try:
        return _read(_external_path(project_id)).strip()
    except OSError:
        return ""


def mark_external_change(project_id: str) -> str:
    revision = uuid.uuid4().hex
    _write_atomic(_external_path(project_id), revision)
    return revision


def load_project(project_id: str) -> SongProject:
    try:
        text = _read(_project_path(project_id))
    except FileNotFoundError:
        raise ProjectNotFound(project_id) from None
    return SongProject.model_validate_json(text)


def delete_project(project_id: str) -> None:
    """Remove a project and its rendered stems. Assets stay untouched."""
    import shutil
    path = _project_path(project_id)
    if not path.exists():
        raise ProjectNotFound(project_id)
    shutil.rmtree(path.parent)
    stems = get_config().stems_dir / project_id
    if stems.exists():
        shutil.rmtree(stems, ignore_errors=True)


def list_projects() -> list[dict]:
    out = []
    projects_dir = get_config().projects_dir
    if not projects_dir.exists():
        return out
    for p in sorted(projects_dir.iterdir()):
        f = p / "project.json"
        if not f.exists():
            continue
        try:
            data = json.loads(_read(f))
            out.append({
                "id": data.get("id", p.name),
                "title": data.get("title", p.name),
                "style": data.get("style", ""),
                "bpm": data.get("bpm"),
                "key": data.get("key"),
                "updated_at": data.get("updated_at"),
                "track_count": len(data.get("tracks", [])),
            })
        except (json.JSONDecodeError, OSError) as e:
            log.warning("unreadable project %s: %s", p, e)
    out.sort(key=lambda d: d.get("updated_at") or "", reverse=True)
    return out


def validate_project_data(data: dict, before: SongProject | None = None
                          ) -> tuple[SongProject | None, list[str]]:
    """Structural (pydantic) + referential (asset registry) validation.
    See validate_references for `before`."""
    try:
        project = SongProject.model_validate(data)
    except ValidationError as e:
        return None, [f"{'.'.join(str(x) for x in err['loc'])}: {err['msg']}"
                      for err in e.errors()]
    errors = validate_references(project, before)
    return (project, errors)


def _broken_references(project: SongProject) -> list[tuple[tuple[str, str], str]]:
    """(what is broken, message) per track that points at something unusable."""
    out: list[tuple[tuple[str, str], str]] = []
    for t in project.tracks:
        sf_id = t.instrument_config.soundfont_asset_id
        if sf_id:
            a = asset_repo.get_asset(sf_id)
            msg = ""
            if a is None:
                msg = f"soundfont asset {sf_id} not found"
            elif a.asset_type != "soundfont":
                msg = f"asset {sf_id} is {a.asset_type}, not a soundfont"
            elif a.is_missing:
                msg = f"soundfont file {a.filename!r} is missing on disk"
            if msg:
                out.append((("soundfont", sf_id), f"track {t.name!r}: {msg}"))
        for c in t.clips:
            if c.clip_type == "sample" and c.source_asset_id:
                a = asset_repo.get_asset(c.source_asset_id)
                msg = ""
                if a is None:
                    msg = f"sample asset {c.source_asset_id} not found"
                elif a.asset_type not in ("sample", "voice_recording"):
                    msg = f"asset {a.filename!r} is {a.asset_type}, not audio"
                elif a.is_missing:
                    msg = f"sample file {a.filename!r} is missing on disk"
                if msg:
                    out.append((("sample", c.source_asset_id),
                                f"track {t.name!r}: {msg}"))
        if t.voice_profile_id:
            from . import voice_profiles
            if voice_profiles.get_profile(t.voice_profile_id) is None:
                out.append((("voice", t.voice_profile_id),
                            f"track {t.name!r}: voice profile "
                            f"{t.voice_profile_id} not found"))
    return out


def validate_references(project: SongProject,
                        before: SongProject | None = None) -> list[str]:
    """Check that referenced assets exist and are of the right type.

    Pass the song as it was in `before` to hear only about references this
    edit broke. A sound file that was moved or deleted must not make the whole
    song read-only: rendering falls back to another sound."""
    known = {key for key, _ in _broken_references(before)} if before else set()
    return [msg for key, msg in _broken_references(project) if key not in known]
