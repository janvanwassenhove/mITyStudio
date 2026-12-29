"""Apply a batch of operations to a project and save it.

One code path for every AI that edits a song: the in-app chat and outside
clients connected through the MCP server.
"""
from __future__ import annotations

from ..models.operations import ChatOperation, OperationResult
from ..models.song import SongProject
from . import operation_applier, project_repo


def apply_and_save(project: SongProject, operations: list[ChatOperation],
                   warnings: list[str]
                   ) -> tuple[SongProject, list[OperationResult]]:
    """Returns (project as saved, results). `warnings` are operations that
    were already rejected before reaching the applier."""
    before = project.model_copy(deep=True)
    sections_before = {s.id for s in project.sections}
    results = operation_applier.apply_operations(project, operations)
    if any(r.applied for r in results):
        # a generated song with voice + lyrics must SING — fill any vocal
        # track whose lyric sections still lack a melody
        from .vocal_autofill import ensure_vocal_melodies
        for line in ensure_vocal_melodies(project):
            results.append(OperationResult(op_type="auto_sing", summary=line,
                                           applied=True))
        # completeness: sections added THIS turn inherit the parts that
        # content-bearing tracks already play — additive only, template-gated
        # (a clip the user deleted stays deleted)
        from .arrangement import fill_new_sections
        new_ids = {s.id for s in project.sections} - sections_before
        for line in fill_new_sections(project, new_ids):
            results.append(OperationResult(op_type="auto_arrange",
                                           summary=line, applied=True))
        # the warm layer the studio added plays the chords as they are now
        from .fuller import follow_changes
        follow_changes(project)
        # objective arrangement digest — surfaces truncated/incomplete songs
        # instead of letting them pass silently
        from . import arrangement_metrics
        m = arrangement_metrics.analyse(project)
        if m["incomplete_reasons"] and any(
                o.op_type in ("create_song", "add_section") for o in operations):
            results.append(OperationResult(
                op_type="(arrangement)", applied=True,
                summary="song check: " + arrangement_metrics.summary_line(m)
                        + " — " + "; ".join(m["incomplete_reasons"][:3])))
    for w in warnings:
        results.append(OperationResult(op_type="(planner)", summary="",
                                       applied=False, error=w))

    if any(r.applied for r in results):
        # final referential validation before persisting
        errors = project_repo.validate_references(project, before)
        if errors:
            # nothing is kept, so nothing may be reported as done
            for r in results:
                r.applied = False
            results.append(OperationResult(
                op_type="(validation)", summary="", applied=False,
                error="; ".join(errors)))
            project = project_repo.load_project(project.id)  # discard changes
        else:
            project_repo.save_project(project)
    return project, results
