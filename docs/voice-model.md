# Voice model & safety rules

## Objects

- **VoiceRecording** — an audio file in `voices/recordings/`, added by upload
  or live microphone recording. Registered as a `voice_recording` asset with
  duration/sample-rate metadata. Original files are never modified.
- **VoiceProfile** — a reusable singing voice, stored in SQLite and mirrored
  as a `voice_profile` asset. Fields: name, source_recording_ids,
  consent_confirmed, consent_notes, performer_alias, vocal_range,
  language_notes, quality_score, status, usage_restrictions, created_at.

## Safety rules (enforced in code, not just documented)

1. Recordings **never** become voice profiles automatically.
2. `POST /api/voice/profiles` returns **403** unless `consent_confirmed=true`
   (`tests/test_voice_and_vocals.py::test_voice_profile_requires_consent`).
3. Consent metadata (`consent_notes`, who/when/how) is stored with the profile.
4. A profile is only used when the user (or a validated chat operation)
   explicitly assigns it to a vocal track; `assign_voice_profile` re-checks
   consent at assignment time.
5. The LLM planning context only lists profiles with confirmed consent, and
   the applier rejects any profile id not in the registry.
6. No features exist to imitate known artists or third parties; adding a
   third-party voice requires that person's consent recorded in
   `consent_notes` / `usage_restrictions`.

## Who sings a track

`app/services/vocal_engine.py`, in this order:

1. the voice profile chosen on the track (`voice_profile_id`);
2. the demo voice chosen on the track (`demo_voice`: `female` or `male`);
3. the first profile with consent and recordings;
4. the female demo voice.

Demo voices are the singing model's own voice, recorded once during
installation so that they stay the same singer. They belong to nobody and need
no consent.

Consent is checked again when a stem is sung, not only when a profile is made.
Without the singing voice nothing is sung: an existing stem stays, and the
result says what to install. There is no synthetic fallback; sounds without
words helped nobody.

### What a recording needs

One clean stretch of about twelve seconds: one person, no music, a quiet room.
`singer/reference.py` finds the best twelve seconds in whatever was recorded.
Speaking is enough, and any language will do. More material only gives it more
to choose from; there is no training.

### Recorded takes (live singing on a track)

Vocal tracks can carry **sample clips** pointing at voice recordings — the
Track inspector's "Record take" button records the microphone and drops the
take at the playhead. Takes are mixed into the vocal stem at render time, so
vocal effects (reverb, robot, telephone, chorus…) apply to them too. When a voice
was chosen on the track, the take is sung back in that voice: timing, melody and
expression stay those of the person who sang.

## Lyrics alignment schema

Stored at `projects/{id}/lyrics_alignment.json`, served in the
PlaybackManifest:

```json
[{"line_id": "...", "section_id": "...", "text": "...",
  "start_time": 12.3, "end_time": 15.1, "confidence": 0.9,
  "words": [{"word": "We're", "start_time": 12.3, "end_time": 12.6,
             "linked_note_id": "..."}]}]
```

Word timings come from melody notes (one syllable per note, words consume
notes per their syllable count); lines without matching notes fall back to an
even spread across their section with `linked_note_id: null`.
