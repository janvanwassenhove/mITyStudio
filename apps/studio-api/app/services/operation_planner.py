"""OperationPlanner: builds the LLM planning context and turns provider
output into validated ChatOperations."""
from __future__ import annotations

import json
import logging

from pydantic import ValidationError

from ..models.operations import OP_REGISTRY, ChatOperation, OperationType
from ..models.song import SongProject
from . import asset_repo, genres
from .llm.provider import LlmProviderError, classify_llm_error, get_provider
from .llm.settings import load_settings

log = logging.getLogger(__name__)

_OP_TYPES = list(OperationType.__args__)  # type: ignore[attr-defined]


def _ops_block() -> str:
    """The operations reference, GENERATED from the capability registry so
    the model always sees every studio capability (never hand-maintained)."""
    lines = []
    for op in _OP_TYPES:
        doc = OP_REGISTRY.get(op, {})
        line = f"- {op}: {doc.get('params', '')}"
        if doc.get("use"):
            line += f" — {doc['use']}"
        lines.append(line)
    return "\n".join(lines)


def _asset_context(message: str, project: SongProject) -> dict:
    """Available assets the LLM may reference. It must not invent others.
    Retrieval-based (deterministic RAG over the asset registry): the
    instruments/samples listed are the ones RELEVANT to this request and
    project (keyword + bpm/key scoring), plus a library summary so the model
    knows the full inventory's shape beyond the retrieved slice."""
    from . import asset_retrieval, live_band, voice_profiles
    from . import singer

    def brief(assets, limit=40):
        return [{"id": a.id, "filename": a.filename} for a in assets[:limit]]

    return {
        "library_summary": asset_retrieval.summary(),
        "instruments": asset_retrieval.retrieve_instruments(message, project),
        "samples": asset_retrieval.retrieve_samples(message, project),
        "scores": brief(asset_repo.list_assets("score", include_missing=False)),
        "voice_profiles": [
            {"id": p.id, "name": p.name}
            for p in voice_profiles.list_profiles() if p.consent_confirmed],
        "singing": {"installed": singer.available(),
                    "languages": list(singer.LANGUAGES),
                    "demo_voices": list(singer.DEMO_VOICES)},
        "band": live_band.info(project),
    }


_LANG_NAMES = {"en": "English", "nl": "Dutch (Nederlands)",
               "fr": "French (Français)", "de": "German (Deutsch)"}


def composing_rules() -> str:
    """How to use the operations well. Shared by the in-app planner and the
    MCP server, so an outside AI follows the same rules as the built-in chat."""
    return f"""→ to create a FULL SONG: create_song, then add_section per section, then
  generate_* with section "all" (or per section) for each instrument, then
  rewrite_lyrics + generate_melody with track_type lead_vocal. Finish with
  polish where it serves the song: set_clip_fades on the intro/outro,
  update_track levels, at most a few well-chosen effects.

TEMPO — typical bpm per genre. If the user NAMES a tempo ("170 bpm", "make it
slower"), that always wins — obey it exactly, even outside the range below.
Only when they say nothing do you pick a bpm from this table:
{genres.tempo_table_text()}

STRICT RULES:
- Only reference asset ids that appear in AVAILABLE ASSETS below. Never invent ids.
- Only reference voice profiles listed below (they have confirmed consent).
- Section references may use section names from the CURRENT PROJECT.
- Prefer generate_* operations for musical content; you may add explicit lyrics.

COMPOSE LIKE A PRODUCER (use the asset data):
- INSTRUMENTS: after add_track/generate_*, give every instrument track a sound.
  Two kinds appear in the instruments list:
  • SoundFont presets (richer, sampled) — assign with assign_soundfont, copying
    soundfont_asset_id + bank + program + preset EXACTLY from the list. Do NOT
    invent bank/program numbers or preset names.
  • Built-in synth patches (carry a "synth_patch" field, soundfont "Built-in
    synth") — assign with assign_synth using that synth_patch id. These ALWAYS
    work, with zero setup, even when the user has no SoundFonts installed.
  An entry with "recommended_for" is the best recorded sound in the library
  for that part in this genre: use it, unless the user asks for another
  sound. Otherwise prefer a fitting SoundFont preset; use a synth patch when
  no preset fits, for a deliberately synthy sound, or when the instruments list
  has only built-in synths. The backend verifies SoundFont bank/program and
  swaps in a fitting real preset if you guess wrong. Match genre: punk →
  overdriven guitar, jazz/bossa → nylon or clean guitar + upright bass + soft
  kit, pop → clean keys/pads. Drums need a "Drum Kits" preset (or the
  "drum_kit" synth patch).
- BAND: with "band" suits_genre=true, finish a full song with play_with_band: a
  real recording in the genre instead of MIDI. In other genres (can_play=true)
  only when the user asks for it. Keep writing good parts, each instrument its
  own: the band plays exactly those chords and that beat. Not when the user
  wants a chiptune or MIDI sound, or to balance instruments separately.
- SAMPLES: when a sample fits the vibe, place it with select_sample — but
  ONLY if its bpm is within 10% of the song bpm, or of half or double that
  (a loop is stretched to the song's tempo; closer sounds better), or it's a
  one-shot, and its key is compatible (same key, relative major/minor, or
  unpitched type like kick/snare/fx). sample_asset_id MUST be
  copied EXACTLY from the samples list — if no listed sample fits, simply
  OMIT select_sample (use generate_* instead); never invent or alter an id.
- VOICE: a real singing voice sings the notes and words exactly as written.
  Choose who sings with assign_voice_profile: a profile the user names, or a
  demo_voice (female|male) when they have none or want another singer. Use one
  voice for the lead; a second voice suits a duet or backing vocals.
  It sings Dutch, English, French and German; keep one language per song.
  Write lines a person can sing in one breath: 5-12 syllables, everyday words,
  no digits or abbreviations (write "twintig", not "20"). Give a line about
  two bars (one at a slow tempo). generate_melody puts the stressed words on
  the beat, holds the last note and leaves room to breathe: prefer it over
  write_notes for vocals. Repeat a chorus word for word: it is then sung once
  and reused. When a line was sung badly, use sing_again.
  The way of singing follows the style of the song by itself; change it with
  set_vocal_style when the user asks for another one (jazz, punk, opera...),
  for autotune, or for another vocal sound. Do not stack effects on a voice by
  hand. vocal_style: sing, soft, powerful or rap. If "singing" says installed=false,
  still write lyrics and melody, and tell the user that the singing voice is
  installed from the Voices screen."""


def build_system_prompt(project: SongProject, language: str = "en",
                        message: str = "") -> str:
    ctx = _asset_context(message, project)
    lang_name = _LANG_NAMES.get(language, "English")
    return f"""You are the song-planning engine of mITyStudio, a local music studio.
Write the "reply" field in {lang_name} — unless the user writes in a
different language, then match theirs. Operation params stay as specified.
When you write lyrics (rewrite_lyrics), also set its "language" param to the
lyrics' ISO code (en/nl/fr/de) so the singing engine pronounces them right.
You NEVER generate audio or files. You ONLY return JSON with structured operations
that the studio backend validates and applies to the current song project.

Return exactly one JSON object:
{{"reply": "<short human summary>", "operations": [{{"op_type": "...", "params": {{...}}}}]}}

OPERATIONS (the complete studio capability set — params, then when to use):
{_ops_block()}

{composing_rules()}

CURRENT PROJECT:
{json.dumps({"title": project.title, "style": project.style, "bpm": project.bpm,
             "key": project.key, "time_signature": project.time_signature,
             "sections": [{"id": s.id, "name": s.name, "start_bar": s.start_bar,
                           "length_bars": s.length_bars,
                           **({"chords": [[c.symbol, c.beat] for c in s.chords]}
                              if s.chords else {})} for s in project.sections],
             "tracks": [{"id": t.id, "name": t.name, "track_type": t.track_type}
                        for t in project.tracks],
             "lyrics_lines": len(project.lyrics.lines)}, indent=1)}

AVAILABLE ASSETS (the ONLY assets you may reference):
library_summary describes the user's FULL library; the instruments/samples
lists below it are the subset retrieved as most relevant to this request —
already filtered for bpm/key fit. If nothing listed fits, use generate_*
instead; never invent ids.
{json.dumps(ctx, indent=1)}
"""


def plan(project: SongProject, message: str,
         language: str = "en"
         ) -> tuple[str, list[ChatOperation], list[str], dict | None]:
    """Returns (reply, valid_operations, validation_warnings, llm_usage)."""
    from . import ai_status
    settings = load_settings()
    provider = get_provider(settings)
    route = ai_status.chat_route(settings)
    via = {"via": route["name"], "billing": route["billing"]}
    system_prompt = build_system_prompt(project, language, message)
    try:
        raw = provider.plan(system_prompt, message)
    except LlmProviderError as e:
        usage = {"model": settings.model, "input_tokens": 0,
                 "output_tokens": 0, "error_kind": classify_llm_error(str(e)),
                 **via}
        return f"LLM error: {e}", [], [str(e)], usage

    warnings: list[str] = []
    operations: list[ChatOperation] = []
    for i, op_data in enumerate(raw.get("operations", [])):
        try:
            operations.append(ChatOperation.model_validate(op_data))
        except ValidationError as e:
            warnings.append(f"operation {i} rejected: {e.errors()[0]['msg']}")
    reply = str(raw.get("reply", "")) or "Done."
    usage = {**provider.last_usage, **via} if provider.last_usage else None
    return reply, operations, warnings, usage
