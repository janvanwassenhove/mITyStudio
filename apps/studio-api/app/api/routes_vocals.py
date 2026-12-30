from __future__ import annotations

from fastapi import APIRouter, HTTPException

from ..services import project_repo, vocal_engine, vocal_sounds
from ..services.project_repo import ProjectNotFound

router = APIRouter(prefix="/api/projects", tags=["vocals"])


def _sings(project, track_id: str, section_id: str) -> bool:
    """In a duet each voice keeps its own sections."""
    track = next((t for t in project.tracks if t.id == track_id), None)
    return track is None or any(c.section_id == section_id for c in track.clips)


@router.post("/{project_id}/vocals/sing-lyrics")
def sing_lyrics(project_id: str, track_id: str | None = None,
                new_tune: bool = False) -> dict:
    """Give every section that has lyrics a sung melody on the Lead Vocal
    track (created if missing). One click from lyrics to singing.
    track_id targets a specific vocal track instead (e.g. to re-phrase after
    changing its singing pace). new_tune writes the melody of every voice
    again, and makes sure that it is another one."""
    from ..models.operations import ChatOperation
    from ..services import operation_applier

    try:
        project = project_repo.load_project(project_id)
    except ProjectNotFound:
        raise HTTPException(404, "project not found")
    lyric_sections = [s for s in project.sections
                      if any(l.section_id == s.id for l in project.lyrics.lines)]
    if not lyric_sections:
        raise HTTPException(422, "this project has no lyrics yet — add some "
                                 "via the chat ('add lyrics about …') first")
    track_ref, track_type = "Lead Vocal", "lead_vocal"
    if track_id:
        tr = next((t for t in project.tracks if t.id == track_id), None)
        if tr is None or tr.track_type not in ("lead_vocal", "backing_vocal"):
            raise HTTPException(404, "vocal track not found")
        track_ref, track_type = tr.id, tr.track_type
    singers = [(track_ref, track_type)]
    if new_tune:
        singers = [(t.id, t.track_type) for t in project.tracks if t.clips and
                   t.track_type in ("lead_vocal", "backing_vocal")] or singers

    def tunes() -> list:
        return [(n.midi_note, round(n.start_beat, 1))
                for t in project.tracks if t.track_type == "lead_vocal"
                for c in t.clips for n in c.note_events]
    before = tunes()
    for _ in range(3):
        results = operation_applier.apply_operations(project, [
            ChatOperation(op_type="generate_melody", params={
                "section": s.id, "track": ref, "track_type": kind})
            for ref, kind in singers for s in lyric_sections
            if not new_tune or _sings(project, ref, s.id)])
        if not new_tune or tunes() != before:
            break
        project.lyrics.tune += 1
    if new_tune:                        # with the sound of today's app
        for t in project.tracks:
            if any(t.id == ref for ref, _ in singers) and any(
                    e.params.get(vocal_sounds.AUTO) for e in t.effects.effects):
                vocal_sounds.put_on(project, t, t.vocal_sound)
    errors = [r.error for r in results if not r.applied and r.error]
    if any(r.applied for r in results):
        project_repo.save_project(project)
    return {"sections_sung": sum(1 for r in results if r.applied),
            "errors": errors}


@router.post("/{project_id}/vocals/render")
def render_vocals(project_id: str) -> dict:
    try:
        project = project_repo.load_project(project_id)
    except ProjectNotFound:
        raise HTTPException(404, "project not found")
    results = vocal_engine.render_vocal_stems(project)
    project_repo.save_stems(project)
    return results
