"""MCP server: drive mITyStudio from Claude, ChatGPT/Codex or Antigravity.

The AI app the user already subscribes to does the thinking and calls these
tools; no provider API key is involved. Every change goes through the same
validated ChatOperations as the in-app chat.

    python -m app.mcp_server                 run (stdio, started by the AI app)
    python -m app.mcp_server --print-config  show how to connect each AI app

See docs/mcp.md.
"""
from __future__ import annotations

import json
import logging
import sys
import threading
from pathlib import Path

from mcp.server.mcpserver import MCPServer
from mcp.server.mcpserver.exceptions import ToolError
from mcp_types import ToolAnnotations
from pydantic import ValidationError

from .config import get_config
from .models.operations import ChatOperation
from .models.song import SongProject
from .services import (arrangement_metrics, asset_repo, asset_retrieval,
                       mix_export, operation_planner, operation_session,
                       project_repo, voice_profiles)

log = logging.getLogger(__name__)

READ = ToolAnnotations(readOnlyHint=True, openWorldHint=False)
WRITE = ToolAnnotations(readOnlyHint=False, destructiveHint=False,
                        openWorldHint=False)
EDIT = ToolAnnotations(readOnlyHint=False, destructiveHint=True,
                       openWorldHint=False)

server = MCPServer(
    "mitystudio",
    title="mITyStudio",
    instructions=(
        "Compose and edit songs in mITyStudio, a local music studio. Call "
        "get_studio_guide once before composing. Then: list_projects or "
        "create_project, search_assets for sounds, apply_operations to make "
        "changes, and check the returned song_check. Never invent asset ids. "
        "The open studio window shows changes within seconds."),
)

# one lock per process: AI apps may call tools in parallel, and each edit is
# a load → change → save cycle
_edit_lock = threading.Lock()
_exports: dict[str, dict] = {}


def _load(project_id: str) -> SongProject:
    # ids are uuid hex; anything else could point outside the projects folder
    if not project_id.isalnum():
        raise ToolError("invalid project id — use list_projects")
    try:
        return project_repo.load_project(project_id)
    except project_repo.ProjectNotFound:
        raise ToolError(f"project {project_id} not found — use list_projects")


def _undo_path(project_id: str) -> Path:
    return get_config().projects_dir / project_id / "before-ai-edit.json"


def _song_check(project: SongProject) -> dict:
    m = arrangement_metrics.analyse(project)
    return {"summary": arrangement_metrics.summary_line(m),
            "still_missing": m["incomplete_reasons"]}


def _overview(project: SongProject) -> dict:
    names = {s.id: s.name for s in project.sections}
    return {
        "id": project.id, "title": project.title, "style": project.style,
        "bpm": project.bpm, "key": project.key,
        "time_signature": project.time_signature,
        "duration_seconds": round(project.duration_seconds(), 1),
        "sections": [s.model_dump() for s in project.sections],
        "tracks": [{
            "id": t.id, "name": t.name, "track_type": t.track_type,
            "instrument": t.instrument_config.model_dump(),
            "volume": t.volume, "pan": t.pan, "mute": t.mute, "solo": t.solo,
            "voice_profile_id": t.voice_profile_id,
            "effects": [e.effect_type for e in t.effects.effects if e.enabled],
            "clips": [{"section": names.get(c.section_id, ""),
                       "clip_type": c.clip_type, "start_beat": c.start_beat,
                       "duration_beats": c.duration_beats,
                       "notes": len(c.note_events)} for c in t.clips],
        } for t in project.tracks],
        "lyrics": [{"section": names.get(line.section_id, ""),
                    "text": line.text} for line in project.lyrics.lines],
        "song_check": _song_check(project),
    }


@server.tool(annotations=READ)
def get_studio_guide() -> str:
    """The full list of studio operations with their params, plus the rules
    for composing well. Read this once before calling apply_operations."""
    return ("OPERATIONS (op_type: params — when to use):\n"
            + operation_planner._ops_block() + "\n\n"
            + operation_planner.composing_rules()
            + "\n\nIn this guide, 'AVAILABLE ASSETS' and 'the instruments/"
              "samples list' mean the result of search_assets, and 'CURRENT "
              "PROJECT' means the result of get_project.")


@server.tool(annotations=READ)
def list_projects() -> list[dict]:
    """All songs in the studio, most recently changed first."""
    return project_repo.list_projects()


@server.tool(annotations=WRITE)
def create_project(title: str, style: str = "", bpm: float = 120,
                   key: str = "C major", time_signature: str = "4/4") -> dict:
    """Create a new empty song and return it with its id."""
    project, errors = project_repo.validate_project_data({
        "title": title, "style": style, "bpm": bpm, "key": key,
        "time_signature": time_signature})
    if project is None:
        raise ToolError("; ".join(map(str, errors)))
    return _overview(project_repo.save_project(project))


@server.tool(annotations=READ)
def get_project(project_id: str) -> dict:
    """A song's sections, tracks, clips, lyrics and what it still misses."""
    return _overview(_load(project_id))


@server.tool(annotations=READ)
def get_track_notes(project_id: str, track: str) -> dict:
    """The exact notes on one track (by name or id). Beats count from the
    start of each clip."""
    project = _load(project_id)
    found = next((t for t in project.tracks if t.id == track
                  or t.name.lower() == track.lower()), None)
    if found is None:
        raise ToolError(f"track {track!r} not found — it has: "
                        + ", ".join(t.name for t in project.tracks))
    return {"track": found.name, "clips": [
        {"section_id": c.section_id, "start_beat": c.start_beat,
         "duration_beats": c.duration_beats,
         "notes": [{"midi_note": n.midi_note, "start_beat": n.start_beat,
                    "duration_beats": n.duration_beats,
                    "velocity": n.velocity} for n in c.note_events]}
        for c in found.clips]}


@server.tool(annotations=READ)
def search_assets(project_id: str, query: str) -> dict:
    """Instruments, samples, scores and voices that fit this song and query
    (for example "warm upright bass"). Only these ids may be used in
    apply_operations."""
    project = _load(project_id)
    return {
        "library_summary": asset_retrieval.summary(),
        "instruments": asset_retrieval.retrieve_instruments(query, project),
        "samples": asset_retrieval.retrieve_samples(query, project),
        "scores": [{"id": a.id, "filename": a.filename} for a in
                   asset_repo.list_assets("score", include_missing=False)[:40]],
        "voice_profiles": [{"id": p.id, "name": p.name}
                           for p in voice_profiles.list_profiles()
                           if p.consent_confirmed],
    }


@server.tool(annotations=EDIT)
def apply_operations(project_id: str, operations: list[dict]) -> dict:
    """Change a song. Each operation is {"op_type": "...", "params": {...}} as
    described by get_studio_guide; they run in order. A failing operation is
    skipped and reported, the others still apply. A whole song can be built in
    one call or a few."""
    valid: list[ChatOperation] = []
    rejected: list[str] = []
    for i, data in enumerate(operations):
        try:
            valid.append(ChatOperation.model_validate(data))
        except ValidationError as e:
            first = e.errors()[0]
            where = ".".join(map(str, first["loc"]))
            rejected.append(f"operation {i} rejected: {where}: {first['msg']}")
    with _edit_lock:
        project = _load(project_id)
        before = project.model_dump_json()
        project, results = operation_session.apply_and_save(
            project, valid, rejected)
        failed_save = any(r.op_type == "(validation)" for r in results)
        saved = any(r.applied for r in results) and not failed_save
        if saved:
            _undo_path(project_id).write_text(before, encoding="utf-8")
            project_repo.mark_external_change(project_id)
    return {"saved": saved,
            "results": [r.model_dump(exclude_none=True) for r in results],
            "song_check": _song_check(project)}


@server.tool(annotations=EDIT)
def undo_last_change(project_id: str) -> dict:
    """Restore the song to how it was before the last apply_operations call.
    One step only; edits made in the studio since then are lost too."""
    with _edit_lock:
        current = _load(project_id)
        path = _undo_path(project_id)
        if not path.exists():
            raise ToolError("nothing to undo")
        project = SongProject.model_validate_json(
            path.read_text(encoding="utf-8"))
        # stem files on disk are not rolled back; keep their current
        # fingerprints so outdated audio is re-rendered, not replayed
        project.stems = current.stems
        project_repo.save_project(project)
        project_repo.mark_external_change(project_id)
        path.unlink()
    return _overview(project)


def _run_export(project: SongProject, formats: list[str]) -> None:
    status = _exports[project.id]
    try:
        # rendering can take minutes: only the stem list goes back into the
        # project, so edits made in the meantime survive
        job = mix_export.export_mix(project, formats, save_project=False)
        with _edit_lock:
            current = project_repo.load_project(project.id)
            current.stems = project.stems
            project_repo.save_project(current)
            project_repo.mark_external_change(project.id)
        status.update(status=job.status, warnings=job.warnings,
                      errors=job.errors, files=[
                          str(get_config().root / f) for f in job.output_files])
    except Exception as e:  # noqa: BLE001 — reported through check_export
        log.exception("export failed")
        status.update(status="failed", errors=[str(e)])


@server.tool(annotations=WRITE)
def start_export(project_id: str, formats: list[str] | None = None) -> dict:
    """Render the song to audio in the background ("wav" and/or "mp3").
    Returns at once; follow it with check_export."""
    wanted = [f.lower() for f in (formats or ["wav"])]
    if not wanted or any(f not in ("wav", "mp3") for f in wanted):
        raise ToolError("formats must be 'wav' and/or 'mp3'")
    with _edit_lock:
        project = _load(project_id)
        if _exports.get(project_id, {}).get("status") == "running":
            return _exports[project_id]
        _exports[project_id] = {"status": "running", "warnings": [],
                                "errors": [], "files": []}
    threading.Thread(target=_run_export, args=(project, wanted),
                     daemon=True).start()
    return {"status": "running", "next": "call check_export"}


@server.tool(annotations=READ)
def check_export(project_id: str) -> dict:
    """Status of the last start_export, with the file paths when completed."""
    _load(project_id)
    if project_id not in _exports:
        raise ToolError("no export started in this session")
    return _exports[project_id]


# --- setup help -------------------------------------------------------------

def connection_config() -> str:
    """Ready-to-paste settings for each AI app, with this machine's paths."""
    python = sys.executable
    env = {"PYTHONPATH": str(Path(__file__).resolve().parents[1]),
           "MITY_ROOT": str(get_config().root)}
    args = ["-m", "app.mcp_server"]
    as_json = json.dumps({"mcpServers": {"mitystudio": {
        "command": python, "args": args, "env": env}}}, indent=2,
        ensure_ascii=False)

    def q(text: str) -> str:
        return json.dumps(text, ensure_ascii=False)   # also valid TOML

    toml = "\n".join([
        "[mcp_servers.mitystudio]", f"command = {q(python)}",
        f"args = [{', '.join(map(q, args))}]",
        "startup_timeout_sec = 60", "tool_timeout_sec = 120", "",
        "[mcp_servers.mitystudio.env]",
        *(f"{k} = {q(v)}" for k, v in env.items())])
    env_flags = " ".join(f'-e "{k}={v}"' for k, v in env.items())
    return f"""\
Claude desktop app
  Settings > Developer > Edit Config, merge this in, restart Claude:

{as_json}

Claude Code
  Run in a terminal (PowerShell or bash):

claude mcp add mitystudio --scope user {env_flags} -- "{python}" {' '.join(args)}

ChatGPT desktop app and Codex
  Add to .codex/config.toml in your user folder, then restart:

{toml}

Google Antigravity
  Merge the same JSON as for the Claude desktop app into
  .gemini/config/mcp_config.json in your user folder.
"""


def main() -> None:
    if "--print-config" in sys.argv[1:]:
        if hasattr(sys.stdout, "reconfigure"):
            sys.stdout.reconfigure(encoding="utf-8")
        print(connection_config())
        return
    get_config().ensure_dirs()
    server.run("stdio")


if __name__ == "__main__":
    main()
