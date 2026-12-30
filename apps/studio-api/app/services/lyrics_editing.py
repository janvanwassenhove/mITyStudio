"""Lyrics editing: version history + melody re-sync.

New words go on the notes the line already has, so that correcting a word
keeps the tune. Only when they do not fit there is the melody of the section
written again (deterministic seed -> stable result for the same structure).
The notes' lyric_syllable values are part of track_fingerprint, so edited
sections automatically re-render on the next play.
"""
from __future__ import annotations

from datetime import datetime, timezone

from ..models.song import LyricsLine, LyricsVersion, SongProject, new_id
from . import lyric_text

_VOCAL_TYPES = ("lead_vocal", "backing_vocal")
HISTORY_CAP = 20


def snapshot(project: SongProject, label: str) -> None:
    """Save the current lines as a version — skipped when nothing changed."""
    doc = project.lyrics
    if doc.history and [l.model_dump() for l in doc.history[-1].lines] \
            == [l.model_dump() for l in doc.lines]:
        return
    doc.history.append(LyricsVersion(
        timestamp=datetime.now(timezone.utc).isoformat(timespec="seconds"),
        label=label,
        lines=[l.model_copy(deep=True) for l in doc.lines]))
    del doc.history[:-HISTORY_CAP]


def resync_section(project: SongProject, section_id: str) -> int:
    """Regenerate vocal melodies of one section from its current lyrics.
    Returns the number of clips re-synced."""
    from .music_gen import generate_vocal_melody
    from .singer.styles import tune_kind

    section = next((s for s in project.sections if s.id == section_id), None)
    if section is None:
        return 0
    lines = [l.text for l in project.lyrics.lines
             if l.section_id == section_id and l.text.strip()]
    resynced = 0
    for track in project.tracks:
        if track.track_type not in _VOCAL_TYPES:
            continue
        for clip in track.clips:
            if (clip.section_id == section_id and clip.clip_type == "midi"
                    and clip.note_events):
                new = generate_vocal_melody(
                    project, section, lines,
                    rap=track.vocal_style == "rap",
                    harmony=track.track_type == "backing_vocal",
                    pace=getattr(track, "vocal_pace", 1.0) or 1.0,
                    loud=tune_kind(track.vocal_style, track.vocal_genre),
                    voice=track.demo_voice)
                clip.note_events = new.note_events
                clip.start_beat = new.start_beat
                clip.duration_beats = new.duration_beats
                resynced += 1
    return resynced


def _reword(project: SongProject, line: LyricsLine, text: str) -> int:
    """Put other words on the notes of one line and leave the tune alone.
    Returns the number of clips changed; 0 when the notes of the line cannot
    be found or the new words do not fit on them."""
    new = lyric_text.line_syllables(text)
    if not new:
        return 0
    plans = []
    for track in project.tracks:
        if track.track_type not in _VOCAL_TYPES:
            continue
        clips = [c for c in track.clips if c.section_id == line.section_id
                 and c.clip_type == "midi" and c.note_events]
        if not clips:
            continue
        if len(clips) > 1:
            return 0
        notes = sorted(clips[0].note_events, key=lambda n: n.start_beat)
        for other in project.lyrics.lines:
            if other.section_id != line.section_id or not other.text.strip():
                continue
            mine = lyric_text.spelled(other.text,
                                      [n.lyric_syllable for n in notes])
            if mine is None:
                return 0
            if other.id == line.id:
                plans.append((clips[0], notes[:len(mine)]))
                break
            notes = notes[len(mine):]
    for _clip, notes in plans:
        # more words than notes: only so far as long notes can be divided
        lengths = [n.duration_beats for n in notes]
        for _ in range(len(new) - len(notes)):
            i = max(range(len(lengths)), key=lengths.__getitem__)
            if lengths[i] < 0.5:
                return 0
            lengths[i] /= 2
            lengths.insert(i, lengths[i])
    for clip, notes in plans:
        struck = [n for n in notes if n.lyric_syllable != lyric_text.HELD]
        if len(new) > len(struck):
            struck = list(notes)             # held notes get words of their own
        while len(new) > len(struck):
            n = max(struck, key=lambda n: n.duration_beats)
            n.duration_beats /= 2
            half = n.model_copy(update={
                "id": new_id(), "start_beat": n.start_beat + n.duration_beats})
            struck.insert(struck.index(n) + 1, half)
            clip.note_events.append(half)
        for k, n in enumerate(struck):
            n.lyric_syllable = new[k] if k < len(new) else lyric_text.HELD
        clip.note_events.sort(key=lambda n: n.start_beat)
    return len(plans)


def update_line(project: SongProject, line_id: str, text: str) -> dict:
    line = next((l for l in project.lyrics.lines if l.id == line_id), None)
    if line is None:
        raise KeyError(f"lyric line {line_id} not found")
    if line.text == text:
        return {"changed": False, "resynced_clips": 0}
    snapshot(project, "edit")
    # a corrected word must not cost the tune of the whole section
    resynced = _reword(project, line, text) if line.section_id else 0
    line.text = text
    if not resynced and line.section_id:
        resynced = resync_section(project, line.section_id)
    return {"changed": True, "resynced_clips": resynced,
            "needs_render": resynced > 0}


def restore_version(project: SongProject, version_id: str) -> dict:
    version = next((v for v in project.lyrics.history if v.id == version_id),
                   None)
    if version is None:
        raise KeyError(f"lyrics version {version_id} not found")
    snapshot(project, "restore")
    project.lyrics.lines = [l.model_copy(deep=True) for l in version.lines]
    resynced = 0
    for sid in {l.section_id for l in project.lyrics.lines if l.section_id}:
        resynced += resync_section(project, sid)
    return {"restored": version.timestamp, "lines": len(version.lines),
            "resynced_clips": resynced, "needs_render": resynced > 0}
