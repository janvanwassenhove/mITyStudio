"""What an AI gets to see of a song, in the chat and through the MCP server."""
import json

import pytest

from app.models.operations import ChatOperation, ChatTurn
from app.services import (operation_applier, operation_planner, project_repo,
                          song_view)
from tests.test_projects import make_project


@pytest.fixture()
def song(client):
    p = project_repo.load_project(make_project(client)["id"])
    ops = [("add_section", {"name": "Verse", "length_bars": 4}),
           ("add_track", {"name": "Low End", "track_type": "bass",
                          "synth_patch": "bass_pluck"}),
           ("generate_bassline", {"section": "Verse", "track": "Low End"}),
           ("rewrite_lyrics", {"section": "Verse",
                               "lines": ["paper boats on the water"]}),
           ("create_vocal_track", {"name": "Singer", "track_type": "lead_vocal",
                                   "demo_voice": "female"}),
           ("update_track", {"track": "Low End", "volume": 0.6}),
           ("add_effect", {"track": "Low End", "effect_type": "reverb",
                           "params": {"mix": 0.3}}),
           ("update_mix", {"master_volume": 0.8})]
    for r in operation_applier.apply_operations(p, [
            ChatOperation(op_type=o, params=d) for o, d in ops]):
        assert r.applied, r.error
    return p


def test_the_ai_sees_sound_effects_singer_words_and_mix(song):
    view = song_view.overview(song)
    bass, singer = view["tracks"]
    assert bass["volume"] == 0.6
    assert bass["sound"].startswith("built-in synth: ")
    assert bass["effects"][0]["effect_type"] == "reverb"
    assert bass["effects"][0]["params"]["mix"] == 0.3
    assert bass["clips"][0]["notes"] > 0 and "-" in bass["clips"][0]["range"]
    assert singer["sung_by"] == "demo voice (female)"
    assert view["lyrics"] == [{"section": "Verse",
                               "text": "paper boats on the water"}]
    assert view["mix"]["master_volume"] == 0.8
    prompt = operation_planner.build_system_prompt(song, "en", "more bass")
    assert "paper boats on the water" in prompt
    assert "built-in synth: " in prompt and '"mix": 0.3' in prompt


def test_the_chat_remembers_what_was_said(song):
    prompt = operation_planner.build_system_prompt(song, "en", "a bit louder", [
        ChatTurn(role="user", text="add a reverb to the bass"),
        ChatTurn(role="assistant", text="Done")])
    assert "USER: add a reverb to the bass" in prompt
    assert "YOU: Done" in prompt
    assert "EARLIER IN THIS CHAT" not in \
        operation_planner.build_system_prompt(song, "en", "a bit louder")


class Curious:
    """Asks to see things before it answers."""

    def __init__(self, *answers):
        self.answers, self.asked = list(answers), []
        self.last_usage = {"model": "x", "input_tokens": 100, "output_tokens": 5}

    def plan(self, _system, message):
        self.asked.append(message)
        return self.answers.pop(0)


LOOK = {"reply": "", "operations": [],
        "look": {"notes": ["low end", "Kazoo"], "sounds": "warm pad"}}
DONE = {"reply": "ok", "operations": [
    {"op_type": "change_tempo", "params": {"bpm": 99}}]}


def test_the_ai_may_look_up_notes_and_sounds_first(song, monkeypatch):
    ai = Curious(LOOK, DONE)
    monkeypatch.setattr(operation_planner, "get_provider", lambda _s: ai)
    reply, ops, _w, usage = operation_planner.plan(song, "copy the bass",
                                                   may_look=True)
    assert reply == "ok" and ops[0].op_type == "change_tempo"
    assert ai.asked[0] == "copy the bass"
    seen = json.loads(ai.asked[1].split(":\n")[-1])
    first = song.tracks[0].clips[0].note_events[0]
    clips = next(v for k, v in seen.items() if k.startswith("notes"))["Low End"]
    assert clips[0]["notes"][0][0] == first.midi_note
    assert seen["not_found"] == ["Kazoo"]
    assert seen["instruments"] and "samples" in seen
    assert usage["input_tokens"] == 200       # both questions are counted


def test_looking_ends_and_is_only_for_the_chat(song, monkeypatch):
    ai = Curious(LOOK, LOOK, {**LOOK, "reply": "sorry"}, DONE)
    monkeypatch.setattr(operation_planner, "get_provider", lambda _s: ai)
    reply, ops, *_ = operation_planner.plan(song, "hm", may_look=True)
    assert (reply, ops, len(ai.asked)) == ("sorry", [], 3)
    assert "cannot look up more" in ai.asked[2]
    ai = Curious(LOOK, DONE)
    operation_planner.plan(song, "hm")
    assert len(ai.asked) == 1
